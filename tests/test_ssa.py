# -*- coding: utf-8 -*-
"""SSA（静态单赋值）回归测试。

验收四块：
  1. SSA 结构：直线代码无 Phi；分支汇合 / 循环头正确插入 Phi，操作数指向正确版本；
  2. 往返对拍：linear -> SSA -> linear，IR 参考求值器输出与树遍历解释器逐行一致；
  3. 原生对拍：往返后的模块仍能被 native64 编译并在内存执行，输出与解释器一致；
  4. 临界边：需要拆分的边生成中转块，且语义不变。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from impor.interpreter import Interpreter, parse_source, strip_header
from impor.ir import Evaluator, Instr
from impor.ir_lower import lower_source
from impor.ssa import (function_to_ssa, ssa_to_body, render_ssa,
                       SSABlock, SSAFunction, SSAValue, Phi,
                       sccp, cse, copy_propagate)


CASES = {
    "straight": 'var a = 1\nvar b = a + 2\nprint(b)\n',
    "if_else": ('var x = 5\nif x > 3\n    set x = 10\nelse\n    set x = 20\n'
                'print(x)\n'),
    "if_no_else": ('var x = 7\nif x > 3\n    set x = 1\nprint(x)\n'),
    "nested_if": ('var x = 0\nif x >= 0\n    if x > 5\n        set x = 10\n'
                  '    else\n        set x = 20\nprint(x)\n'),
    "while_loop": ('var i = 0\nvar s = 0\nwhile i < 10\n    set s = s + i\n'
                   '    set i = i + 1\nprint(s)\n'),
    "while_break": ('var i = 0\nvar s = 0\nwhile true\n    set i = i + 1\n'
                    '    if i > 5\n        break\n    set s = s + i\nprint(s)\n'),
    "multi_function": ('def add(a, b)\n    return a + b\n'
                       'print(add(2, 3))\nprint(add(10, 20))\n'),
    "recursion": ('def fib(n)\n    if n <= 1\n        return n\n'
                  '    return fib(n - 1) + fib(n - 2)\nprint(fib(12))\n'),
    "loop_and_branch": ('var i = 0\nvar c = 0\nwhile i < 20\n'
                        '    if i % 2 == 0\n        set c = c + 1\n'
                        '    set i = i + 1\nprint(c)\n'),
}


def run_interp(src, name="t.impor"):
    out = []
    Interpreter(log_cb=out.append, filename=name).run(
        parse_source(strip_header(src), name))
    return out


def roundtrip_module(module):
    """对模块内全部函数做 SSA 往返，返回改写后的模块。"""
    module.main.body = ssa_to_body(function_to_ssa(module.main), module.main)
    for fn in list(module.funcs):
        fn.body = ssa_to_body(function_to_ssa(fn), fn)
    return module


def run_roundtrip(src, name="t.impor"):
    module = lower_source(strip_header(src), name)
    roundtrip_module(module)
    return Evaluator(module).run()


def run_native_after_roundtrip(src, name="t.impor"):
    from impor.native64 import NativeEmitter
    from impor.pe64 import TEXT_RVA
    from impor import memloader

    module = lower_source(strip_header(src), name)
    roundtrip_module(module)
    emitter = NativeEmitter(module)
    pe = emitter.build()
    main_rva = TEXT_RVA + emitter.asm.labels["__fn___main__"]
    base, _ = memloader.load_pe(pe)
    init_rva = TEXT_RVA + emitter.asm.labels["__rt_heap_init"]
    _, out = memloader.capture_run(base, main_rva, init_rva=init_rva)
    return out.decode("utf-8", "replace").splitlines()


def optimize_ssa(ssafn):
    # 完整 SSA 优化管线：常量传播/死分支 -> 复制归一 -> 公共子表达式消除
    sccp(ssafn)
    copy_propagate(ssafn)
    cse(ssafn)
    return ssafn


def run_optimized(src, name="t.impor"):
    module = lower_source(strip_header(src), name)
    module.main.body = ssa_to_body(optimize_ssa(function_to_ssa(module.main)),
                                   module.main)
    for fn in list(module.funcs):
        fn.body = ssa_to_body(optimize_ssa(function_to_ssa(fn)), fn)
    return Evaluator(module).run()


def run_native_after_optimize(src, name="t.impor"):
    from impor.native64 import NativeEmitter
    from impor.pe64 import TEXT_RVA
    from impor import memloader

    module = lower_source(strip_header(src), name)
    module.main.body = ssa_to_body(optimize_ssa(function_to_ssa(module.main)),
                                   module.main)
    for fn in list(module.funcs):
        fn.body = ssa_to_body(optimize_ssa(function_to_ssa(fn)), fn)
    emitter = NativeEmitter(module)
    pe = emitter.build()
    main_rva = TEXT_RVA + emitter.asm.labels["__fn___main__"]
    base, _ = memloader.load_pe(pe)
    init_rva = TEXT_RVA + emitter.asm.labels["__rt_heap_init"]
    _, out = memloader.capture_run(base, main_rva, init_rva=init_rva)
    return out.decode("utf-8", "replace").splitlines()


class TestSSABuild(unittest.TestCase):
    def test_straight_has_no_phi(self):
        module = lower_source(strip_header(CASES["straight"]), "t.impor")
        ssafn = function_to_ssa(module.main)
        self.assertEqual(sum(len(b.phis) for b in ssafn.blocks), 0)

    def test_if_else_has_phi_with_two_operands(self):
        module = lower_source(strip_header(CASES["if_else"]), "t.impor")
        ssafn = function_to_ssa(module.main)
        phis = [p for b in ssafn.blocks for p in b.phis]
        self.assertEqual(len(phis), 1)
        self.assertEqual(len(phis[0].operands), 2)
        self.assertIsInstance(phis[0].dst, SSAValue)

    def test_while_header_has_phi(self):
        module = lower_source(strip_header(CASES["while_loop"]), "t.impor")
        ssafn = function_to_ssa(module.main)
        phis = [p for b in ssafn.blocks for p in b.phis]
        bases = sorted(p.base for p in phis)
        self.assertEqual(bases, ["i", "s"])
        # 每个循环头 Phi 同时有入口与回边两个操作数
        for p in phis:
            self.assertEqual(len(p.operands), 2)

    def test_render_ssa_mentions_phi(self):
        module = lower_source(strip_header(CASES["if_else"]), "t.impor")
        text = render_ssa(function_to_ssa(module.main))
        self.assertIn("phi", text)


class TestRoundTrip(unittest.TestCase):
    def test_all_cases_match_interpreter(self):
        for name, src in CASES.items():
            with self.subTest(case=name):
                self.assertEqual(run_interp(src), run_roundtrip(src), name)

    def test_repeated_roundtrip_is_stable(self):
        src = CASES["nested_if"]
        module = lower_source(strip_header(src), "t.impor")
        first = Evaluator(roundtrip_module(module)).run()
        second = Evaluator(roundtrip_module(module)).run()
        self.assertEqual(first, second)


class TestNativeParity(unittest.TestCase):
    def test_native_roundtrip_matches_interpreter(self):
        for name in ("straight", "if_else", "while_loop", "multi_function",
                     "recursion", "loop_and_branch"):
            with self.subTest(case=name):
                src = CASES[name]
                self.assertEqual(run_interp(src),
                                 run_native_after_roundtrip(src), name)


class TestCriticalEdge(unittest.TestCase):
    def _build_critical_ssa(self):
        # A(0) 条件块：succ[0]=条件假跳转 B，succ[1]=条件真 fallthrough D；
        # D(2) 含 Phi、pred [A,B]。临界边 A->D（fallthrough）必须拆分，B->D 不拆。
        A = SSABlock(0, None)
        B = SSABlock(1, "L_b")
        D = SSABlock(2, "L_d")
        A.succ, B.succ = [B, D], [D]
        D.pred, B.pred, A.pred = [A, B], [A], []
        x0, x1, xd = SSAValue("x", 0), SSAValue("x", 1), SSAValue("x", 2)
        phi = Phi("x")
        phi.dst, phi.operands = xd, {0: x0, 1: x1}
        D.phis = [phi]
        A.instructions = [Instr("JUMP_IF_FALSE", (x0, "L_b"), 1)]
        B.instructions = [Instr("MOVE", ("tmp", x1), 2),
                          Instr("JUMP", ("L_d",), 2)]
        D.instructions = [Instr("RETURN", (xd,), 3)]
        sf = SSAFunction("f")
        sf.params, sf.blocks, sf.entry_values = [], [A, B, D], {}
        return sf

    def test_split_block_emitted_and_redirected(self):
        from impor.ssa import _split_critical_edges
        sf = self._build_critical_ssa()
        final_blocks, redirect = _split_critical_edges(sf.blocks)
        labels = [b.label for b in final_blocks if b.label]
        self.assertIn("L_split_1", labels)
        # 临界边 A->D 改走拆分块；普通边 B->D 仍直接到 B
        self.assertEqual(redirect[(0, 2)].label, "L_split_1")
        self.assertEqual(redirect[(1, 2)].index, 1)

    def test_fallthrough_linearized_with_explicit_jump(self):
        # fallthrough 被拆后，A 末尾必须补显式 JUMP，避免落入错误的块
        sf = self._build_critical_ssa()

        class FakeFn:
            params, name = [], "f"
        body = ssa_to_body(sf, FakeFn())
        ops = [i.op for i in body]
        # 条件块后紧跟指向拆分块的 JUMP
        jif = ops.index("JUMP_IF_FALSE")
        self.assertEqual(body[jif + 1].op, "JUMP")
        self.assertEqual(body[jif + 1].args[0], "L_split_1")
        # 拆分块上的 MOVE 取 A 路径的值
        split = next(k for k, i in enumerate(body) if i.op == "LABEL"
                     and i.args[0] == "L_split_1")
        self.assertEqual(body[split + 1].op, "MOVE")


class TestOptimizations(unittest.TestCase):
    SCCP_CASES = ("straight", "if_else", "if_no_else", "while_loop",
                  "multi_function", "recursion", "loop_and_branch")

    def test_sccp_keeps_semantics(self):
        for name in self.SCCP_CASES:
            with self.subTest(case=name):
                src = CASES[name]
                module = lower_source(strip_header(src), "t.impor")
                sf = function_to_ssa(module.main)
                sccp(sf)
                module.main.body = ssa_to_body(sf, module.main)
                for fn in list(module.funcs):
                    fn_sf = function_to_ssa(fn)
                    sccp(fn_sf)
                    fn.body = ssa_to_body(fn_sf, fn)
                self.assertEqual(run_interp(src), Evaluator(module).run())

    def test_sccp_folds_constant_branch_and_dead_block(self):
        src = ('if 1 > 0\n    print("yes")\nelse\n    print("no")\n'
               'print(2 + 3 * 4)\n')
        module = lower_source(strip_header(src), "t.impor")
        sf = function_to_ssa(module.main)
        stats = sccp(sf)
        self.assertGreaterEqual(stats["blocks_removed"], 1)
        self.assertGreater(stats["constants"], 0)
        module.main.body = ssa_to_body(sf, module.main)
        self.assertEqual(run_interp(src), Evaluator(module).run())

    def test_cse_eliminates_repeated_expression(self):
        src = ('var a = 3\nvar b = 4\nvar x = a * b + 1\nvar y = a * b + 2\n'
               'print(a * b)\n')
        sf = function_to_ssa(lower_source(strip_header(src), "t.impor").main)
        copy_propagate(sf)
        self.assertGreaterEqual(cse(sf)["eliminated"], 2)

    def test_full_pipeline_matches_interpreter(self):
        for name, src in CASES.items():
            with self.subTest(case=name):
                self.assertEqual(run_interp(src), run_optimized(src))

    def test_full_pipeline_native_matches(self):
        for name in ("straight", "if_else", "while_loop", "multi_function",
                     "recursion", "loop_and_branch"):
            with self.subTest(case=name):
                self.assertEqual(run_interp(CASES[name]),
                                 run_native_after_optimize(CASES[name]))


if __name__ == "__main__":
    unittest.main()
