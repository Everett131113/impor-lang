# -*- coding: utf-8 -*-
"""T2-3 参考实现：朴素栈式机器码生成器（对照 NativeEmitter，去掉寄存器分配）。

输入：一个 NaiveProgram（函数 + 三地址风格 tuple 指令）。
策略：每个变量固定一个栈槽 [rbp-8*(k+1)]，所有运算经 scratch 寄存器 R10/R11，
不做任何寄存器分配或优化。输出经 pe64.link_exe 成 PE。
"""
import sys, os
root = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
sys.path.insert(0, root)
from impor.x64asm import Asm, REG
from impor.pe64 import link_exe

RAX, RCX, RDX, RBX, RSP, RBP, RSI, RDI = (REG["rax"], REG["rcx"], REG["rdx"],
    REG["rbx"], REG["rsp"], REG["rbp"], REG["rsi"], REG["rdi"])
R8, R9, R10, R11 = REG["r8"], REG["r9"], REG["r10"], REG["r11"]
ARG_REGS = [RCX, RDX, R8, R9]


class NaiveEmitter:
    def __init__(self, program):
        self.prog = program
        self.a = Asm()
        self.strings = {}        # 字符串常量符号 -> bytes
        self.imports = {"kernel32.dll": ["GetStdHandle", "WriteFile", "ExitProcess"]}
        self.data = {}

    # ---- 字符串常量池（返回符号名）----
    def _intern(self, s):
        sym = "__s_%d" % len(self.strings)
        self.strings[sym] = s.encode("utf-8")
        return sym

    def emit(self):
        # 运行时例程
        self._rt_write()
        self._rt_int_to_str()
        # 函数
        for fn in self.prog["funcs"]:
            self._emit_fn(fn)
        self._emit_start()
        return link_exe(self.a, self.strings, self.imports, "__start", data=self.data)

    # ---- 栈槽分配 ----
    def _alloc_slots(self, fn):
        slot = {}
        for p in fn["params"]:
            if p not in slot:
                slot[p] = len(slot)
        for ins in fn["body"]:
            for v in self._names_in(ins):
                if v not in slot:
                    slot[v] = len(slot)
        return slot

    def _names_in(self, ins):
        # 收集指令里出现的变量名（dst 与显式 name）
        op = ins[0]
        out = []
        if op in ("const", "load", "binop", "unop", "call"):
            out.append(ins[1])
        if op == "store":
            out.append(ins[1])
        return out

    def _disp(self, slot, name):
        return -8 * (slot[name] + 1)

    def _frame_layout(self, nslots):
        # 变量槽(8*nslots) + shadow(32) + intbuf(32)，整体 16 对齐
        frame = ((8 * nslots + 64 + 15) // 16) * 16
        intbuf_disp = -frame + 32     # RSP+32 起为 intbuf
        return frame, intbuf_disp

    def _emit_fn(self, fn):
        a = self.a
        slot = self._alloc_slots(fn)
        nslots = len(slot)
        frame, intbuf_disp = self._frame_layout(nslots)
        a.label("fn_" + fn["name"])
        a.push(RBP)
        a.mov_rr(RBP, RSP)
        a.sub_rsp(frame)
        # 参数落槽
        for i, p in enumerate(fn["params"]):
            if i < 4:
                a.store(ARG_REGS[i], RBP, self._disp(slot, p))
            else:
                a.load(R10, RBP, 16 + 8 * i)
                a.store(R10, RBP, self._disp(slot, p))
        ep = "__ep_" + fn["name"]
        for ins in fn["body"]:
            self._emit_ins(ins, fn, slot, ep, intbuf_disp)
        a.label(ep)
        a.add_rsp(frame)
        a.pop(RBP)
        a.ret()

    def _load_to(self, name, slot, reg):
        a = self.a
        a.load(reg, RBP, self._disp(slot, name))

    def _emit_ins(self, ins, fn, slot, ep, intbuf_disp):
        a = self.a
        op = ins[0]
        if op == "label":
            a.label("__lb_%s_%s" % (fn["name"], ins[1]))
        elif op == "const":
            _, dst, val = ins
            if isinstance(val, str):
                sym = self._intern(val)
                a.lea_rip(R10, sym)
            else:
                a.mov_imm32(R10, val)
            a.store(R10, RBP, self._disp(slot, dst))
        elif op == "load":
            _, dst, src = ins
            self._load_to(src, slot, R10)
            a.store(R10, RBP, self._disp(slot, dst))
        elif op == "store":
            _, name, src = ins
            self._load_to(src, slot, R10)
            a.store(R10, RBP, self._disp(slot, name))
        elif op == "binop":
            _, dst, bop, l, r = ins
            self._load_to(l, slot, R10)
            self._load_to(r, slot, R11)
            if bop == "+":
                a.alu_rr("add", R10, R11)
            elif bop == "-":
                a.alu_rr("sub", R10, R11)
            elif bop == "*":
                a.mov_rr(RAX, R10)
                a.imul_rr(RAX, R11)
                a.mov_rr(R10, RAX)
            elif bop == "//":
                a.mov_rr(RAX, R10); a.cqo(); a.idiv(R11)
                a.mov_rr(R10, RAX)
            elif bop == "%":
                a.mov_rr(RAX, R10); a.cqo(); a.idiv(R11)
                a.mov_rr(R10, RDX)
            elif bop in ("==", "!=", "<", ">", "<=", ">="):
                cc = {"==": "je", "!=": "jne", "<": "jl", ">": "jg",
                      "<=": "jle", ">=": "jge"}[bop]
                a.xor_rr(RAX, RAX)            # 先清零（在 cmp 之前，不破坏后续标志）
                a.alu_rr("cmp", R10, R11)
                a.setcc(cc, RAX)
                a.mov_rr(R10, RAX)
            elif bop == "and":
                a.alu_rr("and", R10, R11)
            elif bop == "or":
                a.alu_rr("or", R10, R11)
            a.store(R10, RBP, self._disp(slot, dst))
        elif op == "unop":
            _, dst, uop, s = ins
            self._load_to(s, slot, R10)
            if uop == "-":
                a.neg(R10)
            elif uop == "not":
                a.xor_rr(RAX, RAX); a.test_rr(R10, R10); a.setcc("je", RAX)
                a.mov_rr(R10, RAX)
            a.store(R10, RBP, self._disp(slot, dst))
        elif op == "jump":
            a.jmp("__lb_%s_%s" % (fn["name"], ins[1]))
        elif op == "jfalse":
            self._load_to(ins[1], slot, R10)
            a.test_rr(R10, R10)
            a.jcc("je", "__lb_%s_%s" % (fn["name"], ins[2]))
        elif op == "call":
            dst, callee = ins[1], ins[2]
            args = ins[3:]
            for i, an in enumerate(args):
                if i < 4:
                    self._load_to(an, slot, ARG_REGS[i])
                else:
                    self._load_to(an, slot, R10)
                    a.store(R10, RSP, 32 + 8 * (i - 4))
            a.call("fn_" + callee)
            a.store(RAX, RBP, self._disp(slot, dst))
        elif op == "return":
            self._load_to(ins[1], slot, RAX)
            a.jmp(ep)
        elif op == "print":
            self._emit_print_int(ins[1], slot, intbuf_disp)

    def _emit_print_int(self, src, slot, intbuf_disp):
        a = self.a
        # RCX=值，RDX=intbuf，调用 int_to_str（RSP 保持帧底，对齐且含 shadow）
        self._load_to(src, slot, RCX)
        a.lea_mem(RDX, RBP, intbuf_disp)
        a.call("__rt_int_to_str")        # RAX=len
        a.lea_mem(RCX, RBP, intbuf_disp)
        a.mov_rr(RDX, RAX)
        a.call("__rt_write")
        # 换行符
        a.mov_imm32(R10, 10)
        a.store_byte(R10, RBP, intbuf_disp)
        a.lea_mem(RCX, RBP, intbuf_disp)
        a.mov_imm32(RDX, 1)
        a.call("__rt_write")

    def _emit_start(self):
        a = self.a
        a.label("__start")
        a.push(RBP)
        a.mov_rr(RBP, RSP)
        a.sub_rsp(48)
        a.call("fn___main")
        a.xor_rr(RCX, RCX)
        a.call_rip("ExitProcess")

    # ---- 最小运行时（与 native64 同语义，自包含）----
    def _rt_write(self):
        a = self.a
        a.label("__rt_write")
        a.push(RBP); a.mov_rr(RBP, RSP); a.sub_rsp(48)
        a.store(RCX, RBP, -8); a.store(RDX, RBP, -16)
        a.mov_imm64(RCX, -11)
        a.call_rip("GetStdHandle")
        a.mov_rr(RCX, RAX)
        a.load(RDX, RBP, -8)
        a.load(R8, RBP, -16)
        a.lea_mem(R9, RBP, -24)
        a.xor_rr(R10, R10)
        a.store(R10, RSP, 32)
        a.call_rip("WriteFile")
        a.raw(b"\xC9"); a.ret()

    def _rt_int_to_str(self):
        a = self.a
        a.label("__rt_int_to_str")
        a.push(RBP); a.mov_rr(RBP, RSP); a.sub_rsp(48)
        a.store(RDX, RBP, -8)
        a.mov_rr(R8, RDX)
        a.mov_rr(RAX, RCX)
        a.xor_rr(R11, R11)
        a.test_rr(RAX, RAX); a.jcc("jns", "__n_pos")
        a.mov_imm32(R10, 45); a.store_byte(R10, R8, 0)
        a.alu_ri("add", R8, 1); a.neg(RAX)
        a.label("__n_pos")
        a.mov_imm32(R10, 10)
        a.label("__n_l")
        a.xor_rr(RDX, RDX); a.udiv(R10)
        a.alu_ri("add", RDX, 48); a.push(RDX)
        a.alu_ri("add", R11, 1)
        a.test_rr(RAX, RAX); a.jcc("jne", "__n_l")
        a.label("__n_p")
        a.pop(RCX); a.store_byte(RCX, R8, 0); a.alu_ri("add", R8, 1)
        a.alu_ri("sub", R11, 1); a.jcc("jne", "__n_p")
        a.xor_rr(R10, R10); a.store_byte(R10, R8, 0)
        a.load(R10, RBP, -8)
        a.mov_rr(RAX, R8); a.alu_rr("sub", RAX, R10)
        a.raw(b"\xC9"); a.ret()
