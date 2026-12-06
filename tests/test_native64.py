# -*- coding: utf-8 -*-
"""原生 x64 后端（真 AOT，零外部工具链）回归测试。

锁定六件事：
1. x64asm 指令编码器：关键指令逐字节正确，REX/ModR/M/立即数与标签回填无误；
2. pe64 链接器：产出结构合法的 PE32+（MZ/PE 签名、节区、对齐、kernel32 导入）；
3. 标量类型推断：int/bool/str 判定、比较为 bool、跨函数实参前向传播；
4. 端到端：生成的 exe 真实运行，退出码 0 且输出正确（含递归、6 参数、深 spill）；
5. 与树遍历解释器逐字节对拍；
6. 能力边界（浮点/容器/内建/参数过多）编译期干净 BackendError，不写 crash.log。

整条链路不调用任何外部汇编器/链接器/编译器。
"""
import os
import struct
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from impor.x64asm import Asm, REG  # noqa: E402
from impor import pe64, memloader  # noqa: E402
from impor.native64 import (  # noqa: E402
    build_exe_from_source, run_source_in_memory, infer_types,
    T_INT, T_BOOL, T_STR)
from impor.interpreter import (  # noqa: E402
    Interpreter, ImporException, strip_header, parse_source)
from impor.ir_lower import lower_source  # noqa: E402
from impor.irop import optimize_module  # noqa: E402


# ============================================================
# 辅助
# ============================================================
def asm_bytes(fn):
    a = Asm()
    fn(a)
    return a.finish()


def build_module(source):
    module = lower_source(source, "<test>")
    optimize_module(module)
    return module


def interp_bytes(source):
    outs = []
    Interpreter(log_cb=lambda t: outs.append(t)).run(
        parse_source(strip_header(source), "t.impor"))
    return "".join(t + "\n" for t in outs).encode()


# ============================================================
# 1. 指令编码器逐字节对照
# ============================================================
class TestEncoderBytePatterns(unittest.TestCase):
    def test_mov_rr_basic(self):
        # mov rax, rbx -> 48 89 d8
        self.assertEqual(
            asm_bytes(lambda a: a.mov_rr(REG["rax"], REG["rbx"])),
            b"\x48\x89\xd8")

    def test_mov_rr_high_number_rex(self):
        # mov r12, rax（高编号目标需 REX.B）-> 49 89 c4
        self.assertEqual(
            asm_bytes(lambda a: a.mov_rr(REG["r12"], REG["rax"])),
            b"\x49\x89\xc4")

    def test_push_pop(self):
        # push rbx -> 53；pop rdi -> 5f
        self.assertEqual(asm_bytes(lambda a: a.push(REG["rbx"])), b"\x53")
        self.assertEqual(asm_bytes(lambda a: a.pop(REG["rdi"])), b"\x5f")

    def test_alu_ri_imm8(self):
        # add rax, 5 -> 48 83 c0 05
        self.assertEqual(
            asm_bytes(lambda a: a.alu_ri("add", REG["rax"], 5)),
            b"\x48\x83\xc0\x05")

    def test_alu_ri_negative_imm8(self):
        # add rax, -128（合法有符号 imm8）-> 48 83 c0 80
        self.assertEqual(
            asm_bytes(lambda a: a.alu_ri("add", REG["rax"], -128)),
            b"\x48\x83\xc0\x80")

    def test_alu_ri_128_forces_imm32(self):
        # 回归：sub rsp,128 必须走 imm32。旧 bug 把 128 塞进 imm8，
        # 字节 0x80 被硬件解释成 -128，栈帧方向反掉导致退出访问违例。
        # 正确：48 81 ec 80 00 00 00（7 字节），而非 48 83 ec 80。
        self.assertEqual(
            asm_bytes(lambda a: a.alu_ri("sub", REG["rsp"], 128)),
            b"\x48\x81\xec\x80\x00\x00\x00")

    def test_imm8_imm32_boundary(self):
        # 127 仍走 imm8；128 起走 imm32
        self.assertEqual(
            asm_bytes(lambda a: a.alu_ri("add", REG["rax"], 127)),
            b"\x48\x83\xc0\x7f")
        self.assertEqual(
            asm_bytes(lambda a: a.alu_ri("add", REG["rax"], 128)),
            b"\x48\x81\xc0\x80\x00\x00\x00")

    def test_nop_ret(self):
        self.assertEqual(asm_bytes(lambda a: a.nop()), b"\x90")
        self.assertEqual(asm_bytes(lambda a: a.ret()), b"\xc3")

    def test_setcc(self):
        # sete al -> 0f 94 c0
        self.assertEqual(
            asm_bytes(lambda a: a.setcc("je", REG["rax"])),
            b"\x0f\x94\xc0")

    def test_udiv(self):
        # div r10（高编号需 REX.B）-> 49 f7 f2
        self.assertEqual(
            asm_bytes(lambda a: a.udiv(REG["r10"])),
            b"\x49\xf7\xf2")

    def test_test_rr(self):
        # test rax,rax -> 48 85 c0
        self.assertEqual(
            asm_bytes(lambda a: a.test_rr(REG["rax"], REG["rax"])),
            b"\x48\x85\xc0")

    def test_internal_label_fixup(self):
        def build(a):
            a.jmp("L")
            a.label("L")
            a.nop()
        # e9 <rel32=0> 90
        self.assertEqual(asm_bytes(build), b"\xe9\x00\x00\x00\x00\x90")

    def test_undefined_symbol_raises(self):
        def build(a):
            a.jmp("missing")
        with self.assertRaises(ValueError):
            asm_bytes(build)


# ============================================================
# 2. PE32+ 链接器结构
# ============================================================
class TestLinkerStructure(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.exe = build_exe_from_source("print(1)", "t.impor")

    def test_mz_signature(self):
        self.assertEqual(self.exe[:2], b"MZ")

    def test_pe_signature_and_machine(self):
        pe_off = struct.unpack_from("<I", self.exe, 0x3C)[0]
        self.assertEqual(self.exe[pe_off:pe_off + 4], b"PE\0\0")
        # Machine = AMD64 (0x8664)，紧跟 PE 签名
        self.assertEqual(
            struct.unpack_from("<H", self.exe, pe_off + 4)[0], 0x8664)

    def test_optional_header_magic(self):
        pe_off = struct.unpack_from("<I", self.exe, 0x3C)[0]
        # COFF 头 20 字节后是可选头 Magic
        self.assertEqual(
            struct.unpack_from("<H", self.exe, pe_off + 24)[0], 0x20B)

    def test_section_names(self):
        self.assertIn(b".text", self.exe)
        self.assertIn(b".rdata", self.exe)

    def test_file_alignment(self):
        self.assertEqual(len(self.exe) % pe64.FILE_ALIGN, 0)

    def test_kernel32_imports_present(self):
        self.assertIn(b"kernel32.dll", self.exe)
        self.assertIn(b"ExitProcess", self.exe)
        self.assertIn(b"WriteFile", self.exe)
        self.assertIn(b"GetStdHandle", self.exe)


# ============================================================
# 3. 类型推断
# ============================================================
class TestTypeInference(unittest.TestCase):
    def test_fib_param_and_return_int(self):
        src = (
            "def fib(n){ if n<2 { return n } "
            "return fib(n-1)+fib(n-2) }\nprint(fib(5))")
        envs, ret = infer_types(build_module(src))
        self.assertEqual(envs["fib"]["n"], T_INT)
        self.assertEqual(ret["fib"], T_INT)

    def test_comparison_is_bool(self):
        envs, _ = infer_types(build_module("var x = 3\nvar y = x > 1"))
        self.assertEqual(envs["__main__"]["y"], T_BOOL)

    def test_string_var(self):
        envs, _ = infer_types(build_module('var s = "hi"'))
        self.assertEqual(envs["__main__"]["s"], T_STR)

    def test_int_var(self):
        envs, _ = infer_types(build_module("var x = 42"))
        self.assertEqual(envs["__main__"]["x"], T_INT)

    def test_peek_returns_int(self):
        # peek64 必须推断成 int。它一旦是 unknown，`if a == b` 两侧都未知，
        # 原生档要调 __rt_eq_dyn 做运行时分派，裸机档直接链接失败（E1099）。
        src = ("def f(){\n var a = 0\n raw { a = peek64(0x1000) }\n"
               " return a }\n")
        envs, ret = infer_types(build_module(src))
        self.assertEqual(envs["f"]["a"], T_INT)
        self.assertEqual(ret["f"], T_INT)

    def test_port_and_os_builtins_return_int(self):
        src = ("def f(){\n var a = 0\n var b = 0\n"
               " raw { a = inb(0x60)\n b = os_strlen(0x1000) }\n"
               " return a + b }\n")
        envs, _ = infer_types(build_module(src))
        self.assertEqual(envs["f"]["a"], T_INT)
        self.assertEqual(envs["f"]["b"], T_INT)


# ============================================================
# 4 & 5. 端到端真实运行 + 与解释器对拍
# ============================================================
FIB_SRC = (
    "def fib(n){ if n<2 { return n } "
    "return fib(n-1)+fib(n-2) }\n")

DEEP_SRC = "".join(
    "var v%d = %d\n" % (i, i) for i in range(1, 13)) + \
    "print(" + "+".join("v%d" % i for i in range(1, 13)) + ")\n"


class TestEndToEndRun(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="native64_")
        self.addCleanup(
            lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))

    def run_exe(self, source):
        return run_source_in_memory(source, "t.impor")

    def _check(self, source, expected):
        r = self.run_exe(source)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, expected)

    def test_arithmetic(self):
        self._check("print(1 + 2 * 3)", b"7\n")

    def test_control_flow(self):
        self._check(
            "var i=0\nvar s=0\nwhile i<10 { s=s+i\n i=i+1 }\nprint(s)",
            b"45\n")

    def test_if_else(self):
        self._check(
            "var x=7\nif x>5 { print(100) } else { print(200) }",
            b"100\n")

    def test_fib_recursion(self):
        self._check(FIB_SRC + "print(fib(20))", b"6765\n")

    def test_six_stack_arguments(self):
        self._check(
            "def f(a,b,c,d,e,f){ return a+b+c+d+e+f }"
            "\nprint(f(1,2,3,4,5,6))",
            b"21\n")

    def test_deep_spill(self):
        # 关键回归：work_size 达到/超过 128，退出不得访问违例
        r = self.run_exe(DEEP_SRC)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, b"78\n")

    def test_negative_and_int64_min(self):
        self._check("print(-42)", b"-42\n")
        self._check(
            "print(-9223372036854775808)", b"-9223372036854775808\n")

    def test_boolean_and_string(self):
        self._check('print(true)\nprint(false)', b"True\nFalse\n")
        self._check('print("hello world")', b"hello world\n")

    def test_dict_str_key(self):
        self._check(
            'var d = {"a": 1, "b": 2, "c": 3}\n'
            'print(d["a"])\nprint(d["c"])',
            b"1\n3\n")

    def test_dict_update_and_add(self):
        self._check(
            'var d = {"a": 1}\n'
            'd["a"] = 20\nd["x"] = 99\n'
            'print(d["a"])\nprint(d["x"])\nprint(len(d))',
            b"20\n99\n2\n")

    def test_dict_int_key(self):
        self._check(
            'var d = {}\nd[5] = 50\nprint(d[5])',
            b"50\n")

    def test_dict_grow_rehash(self):
        self._check(
            'var d = {}\nvar i = 0\n'
            'while i < 30 {\n d[i] = i * 10\n i = i + 1\n}\n'
            'print(len(d))\nprint(d[0])\nprint(d[25])\nprint(d[29])',
            b"30\n0\n250\n290\n")


class TestByteParityWithInterpreter(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="native64par_")
        self.addCleanup(
            lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))

    def _parity(self, source):
        r = run_source_in_memory(source, "t.impor")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, interp_bytes(source))

    def test_mixed_scalar_program(self):
        self._parity(
            "print(17 % 5)\nprint(2 == 2)\nprint(3 > 4)\n"
            "print(1 < 2 and 5 >= 5)\nprint(not false)")

    def test_fib_and_loop(self):
        self._parity(FIB_SRC + "print(fib(15))\n"
                     "var i=0\nvar s=0\nwhile i<50 { s=s+i\n i=i+1 }\n"
                     "print(s)")

    def test_deep_spill_parity(self):
        self._parity(DEEP_SRC)

    def test_enum_cross_function(self):
        # 枚举成员是编译期常量，独立函数内引用必须内联为字面量，
        # 而不是被当成该函数帧里未初始化的局部变量。
        self._parity(
            "enum Color { RED, GREEN, BLUE }\n"
            "def name_of(c)\n"
            "    if c == Color.RED\n"
            "        return \"红\"\n"
            "    if c == Color.GREEN\n"
            "        return \"绿\"\n"
            "    return \"蓝\"\n"
            "print(name_of(Color.GREEN))\n"
            "print(name_of(Color.RED))\n"
            "print(name_of(Color.BLUE))\n"
            "print(Color.RED, Color.GREEN, Color.BLUE)")

    def test_generic_monomorphization(self):
        # 一份泛型函数被 int/float/str 混合调用：单态化后每个特化的
        # 参数/返回类型与调用点一致，输出与解释器逐字节相同。
        self._parity(
            "def max2 < T >(a : T, b : T) -> T\n"
            "    if a > b\n"
            "        return a\n"
            "    return b\n"
            "def ident < T >(x : T) -> T\n"
            "    return x\n"
            "print(max2(9, 2))\n"
            "print(max2(2.5, 3.5))\n"
            "print(ident(\"hi\"))\n"
            "print(ident(7))")


# ============================================================
# 6. 能力边界：干净拒绝，不写 crash.log
# ============================================================
class TestRejections(unittest.TestCase):
    def _assert_backend_error(self, source):
        with self.assertRaises(ImporException) as cm:
            build_exe_from_source(source, "t.impor")
        self.assertEqual(cm.exception.name, "BackendError")

    def _run_stdout(self, source):
        return run_source_in_memory(source, "t.impor")

    def test_float_print(self):
        r = self._run_stdout("print(1.5)")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, b"1.5\n")

    def test_float_division(self):
        r = self._run_stdout("print(3 / 2)")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, b"1.5\n")

    def test_list_rejected(self):
        self._assert_backend_error("var a=[1,2,3]\nprint(a)")

    def test_str_index_supported(self):
        # 字符串下标已由 __rt_str_char 支持（返回单字符堆字符串），不再报错
        r = self._run_stdout('var s="abc"\nprint(s[0])')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, b"a\n")

    def test_builtin_rejected(self):
        # abs 等未映射到原生后端的内建仍应在编译期干净拒绝
        self._assert_backend_error('print(abs(-5))')

    def test_many_params_stack_passed(self):
        # 10 个参数（前 4 寄存器，后 6 走栈），求和验证
        params = ", ".join("p%d" % i for i in range(10))
        args = ", ".join(str(i + 1) for i in range(10))
        body = " + ".join("p%d" % i for i in range(10))
        src = "def f(%s){ return %s }\nprint(f(%s))" % (params, body, args)
        r = self._run_stdout(src)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, b"55\n")

    def test_many_params_mixed_float(self):
        # 整数/浮点混合，含未使用参数，与解释器对拍
        src = ("def g(a, b, c, d, e, f, g2, h){ return a + c + e + g2 + h }\n"
               "print(g(1, 2.5, 3, 4.0, 5, 6, 7, 8))")
        r = self._run_stdout(src)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, b"24\n")

    def test_nested_call_many_args(self):
        # 嵌套调用：b 内调用 6 参数 a，a 内整数 BINOP（回归 #30 类型推断 bug）
        src = ("def a(x1,x2,x3,x4,x5,x6){ return x1+x2+x3+x4+x5+x6 }\n"
               "def b(){ return a(1,2,3,4,5,6) }\nprint(b())")
        r = self._run_stdout(src)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, b"21\n")

    def test_nested_call_float_mix(self):
        # 嵌套调用且参数含浮点，验证整数/浮点寄存器与栈帧不串扰
        src = ("def a(x1,x2,x3,x4,x5,x6){ return x1+x2+x3+x4+x5+x6 }\n"
               "def b(){ return a(1.0,2,3.0,4,5,6.0) }\nprint(b())")
        r = self._run_stdout(src)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, b"21.0\n")

    def test_recursive_stack_frames(self):
        # 深度递归：每帧参数经寄存器/栈传递，验证嵌套帧互不串扰
        src = ("def sumto(n, acc){ if(n==0){ return acc } "
               "return sumto(n-1, acc+n) }\nprint(sumto(100, 0))")
        r = self._run_stdout(src)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, b"5050\n")

    def test_no_crash_log_written(self):
        from impor.stability import crash_log_path
        cp = crash_log_path()
        before = os.path.getmtime(cp) if os.path.exists(cp) else None
        for src in ("var a=[1]\nprint(a)", 'var s="a"\nprint(s[0])',
                    'print(len("x"))'):
            try:
                build_exe_from_source(src, "t.impor")
            except ImporException:
                pass
        after = os.path.getmtime(cp) if os.path.exists(cp) else None
        self.assertEqual(before, after)


# ============================================================
# 7. 原生浮点（SSE2 + dtoa）端到端
# ============================================================
class TestNativeFloat(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="native64flt_")
        self.addCleanup(
            lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))

    def _check(self, source, expected):
        r = run_source_in_memory(source, "t.impor")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, expected)

    def test_float_constant_and_print(self):
        self._check("print(0.1)", b"0.1\n")
        self._check("print(1.0)", b"1.0\n")
        self._check("print(0.5)", b"0.5\n")
        self._check("print(-0.1)", b"-0.1\n")

    def test_float_arithmetic(self):
        self._check("print(0.1 + 0.2)", b"0.30000000000000004\n")
        self._check("print(1.5 - 0.5)", b"1.0\n")
        self._check("print(2.5 * 2)", b"5.0\n")
        self._check("print(10 / 4)", b"2.5\n")

    def test_float_compare(self):
        self._check("print(0.1 < 0.2)", b"True\n")
        self._check("print(0.2 < 0.1)", b"False\n")
        self._check("print(2.0 <= 2.0)", b"True\n")
        self._check("print(3.0 >= 4.0)", b"False\n")
        self._check("print(1.5 == 1.5)", b"True\n")
        self._check("print(1.5 != 1.5)", b"False\n")

    def test_float_function_args_and_return(self):
        src = ("def add(x, y) { return x + y }\n"
               "def sq(x) { return x * x }\n"
               "print(add(1.1, 2.2))\nprint(sq(3.0))")
        self._check(src, b"3.3000000000000003\n9.0\n")

    def test_float_mixed_and_loop(self):
        src = ("var x = 0.0\nvar i = 1\nwhile i <= 5 {"
               " x = x + 0.1\n i = i + 1 }\nprint(x)\n"
               "print(3 + 1.5)")
        self._check(src, b"0.5\n4.5\n")

    def test_float_parity_with_interpreter(self):
        src = ("var a = 1.25\nvar b = 2.5\nprint(a + b)\nprint(a * b)\n"
               "print(b / a)\nprint(a < b)\nprint(-a)")
        r = run_source_in_memory(src, "t.impor")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, interp_bytes(src))


class TestAtodRuntime(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="atodrt_")
        self.addCleanup(
            lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))

    def _build_and_run(self, strings):
        import random as _random
        from impor.atod_rt import AtodRt, LBL_ATOD
        from impor.dtoa_rt import DtoaRt, RDATA_STRINGS
        RBP = REG["rbp"]; RCX = REG["rcx"]; RDX = REG["rdx"]; RAX = REG["rax"]
        a = Asm()
        a.label("__rt_write")
        a.push(RBP); a.mov_rr(RBP, REG["rsp"]); a.sub_rsp(48)
        a.store(RCX, RBP, -8); a.store(RDX, RBP, -16)
        a.mov_imm64(RCX, -11); a.call_rip("GetStdHandle")
        a.mov_rr(RCX, RAX); a.load(RDX, RBP, -8)
        a.load(REG["r8"], RBP, -16); a.lea_mem(REG["r9"], RBP, -24)
        a.xor_rr(REG["r10"], REG["r10"])
        a.store(REG["r10"], REG["rsp"], 32)
        a.call_rip("WriteFile"); a.raw(b"\xC9"); a.ret()
        DtoaRt(a).emit(); AtodRt(a).emit()
        rdata = {}
        for i, s in enumerate(strings):
            rdata["S%d" % i] = s.encode() + b"\0"
        rdata.update(RDATA_STRINGS)
        n = len(strings); buf = 8 * n
        frame = (buf + 16 + 15) & ~15
        a.label("__atod_body")
        a.push(RBP); a.mov_rr(RBP, REG["rsp"]); a.sub_rsp(frame)
        base = -buf
        for i in range(n):
            a.lea_rip(RCX, "S%d" % i); a.call(LBL_ATOD)
            a.store(RAX, RBP, base + 8 * i)
        a.lea_mem(RCX, RBP, base); a.mov_imm32(RDX, buf)
        a.call("__rt_write")
        a.raw(b"\xC9")                         # leave
        a.ret()
        a.label("__start")
        a.call("__atod_body")
        a.xor_rr(RCX, RCX); a.call_rip("ExitProcess")
        pe = pe64.link_exe(
            a, rdata, {"kernel32.dll": [
                "GetStdHandle", "WriteFile", "ExitProcess"]}, "__start")
        bbase, _ = memloader.load_pe(pe)
        rva = pe64.TEXT_RVA + a.labels["__atod_body"]
        rc, out = memloader.capture_run(bbase, rva)
        return struct.unpack("<%dQ" % n, out[:buf])

    def _assert_parity(self, strings):
        got = self._build_and_run(strings)
        expect = [struct.unpack("<Q", struct.pack("<d", float(s)))[0]
                  for s in strings]
        for s, g, e in zip(strings, got, expect):
            self.assertEqual(g, e, "atod mismatch %r" % s)

    def test_boundary_and_special(self):
        self._assert_parity([
            "0", "-0", "0.0", "1", "-1", "0.5", "1.5", "2.5", "0.125",
            "0.1", "0.2", "3.141592653589793", "2.2250738585072014e-308",
            "1.7976931348623157e308", "5e-324", "1e308", "1e309",
            "9007199254740992", "9007199254740993", "4503599627370496",
            "123456789012345678901234567890", "1.0000000000000002",
            "1e-323", "1e-324", "9999999999999999.0"])

    def test_random_batch(self):
        import random
        rng = random.Random(49)
        strings = []
        for _ in range(220):
            s = rng.choice(["", "-"])
            ni = rng.randint(1, 12)
            s += "".join(rng.choice("0123456789") for _ in range(ni))
            if rng.random() < 0.75:
                s += "." + "".join(
                    rng.choice("0123456789") for _ in range(rng.randint(1, 16)))
            if rng.random() < 0.55:
                s += rng.choice(["e", "E"]) + str(rng.randint(-320, 308))
            strings.append(s)
        self._assert_parity(strings)


if __name__ == "__main__":
    unittest.main(verbosity=2)
