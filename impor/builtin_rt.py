# -*- coding: utf-8 -*-
"""Impor 原生后端内建函数运行时（len/int/str/ord/chr）。

本模块只发射独立的运行时例程（遵循 Win64 调用约定），调用点的类型分流在
native64.py 内完成。所有例程入口（call 之后）rsp ≡ 8 mod16，push rbp 后回到 0。

例程清单：
  __rt_abort     写错误信息到 stderr 并 ExitProcess(1)（不返回）
  __rt_u8len     RCX=str -> RAX=字符数（UTF-8 码点计数，非字节数）
  __rt_ord       RCX=str -> RAX=首字符码点（空串 abort）
  __rt_chr       RCX=码点 RDX=buf -> RAX=buf（UTF-8 编码，越界 abort）
  __rt_int_str   RCX=str RDX=buf -> RAX=整数（atod 后截断，解析失败为 0）
"""
from .x64asm import REG
from .heap_rt import (G_SYM, G_LINE, TAG_STR, TAG_RAW, L1, L2, L3, L4, L5,
                     MEM_COMMIT_RESERVE, PAGE_READWRITE)

# GPR
RAX, RCX, RDX, RBX, RSP, RBP, RSI, RDI = (
    REG["rax"], REG["rcx"], REG["rdx"], REG["rbx"], REG["rsp"],
    REG["rbp"], REG["rsi"], REG["rdi"])
R8, R9, R10, R11 = REG["r8"], REG["r9"], REG["r10"], REG["r11"]
XMM0 = 0

# 错误信息（rdata，NUL 结尾）
M_ORD_EMPTY = "__bim_ord_empty"
M_CHR_RANGE = "__bim_chr_range"
M_DIV_ZERO = "__bim_div_zero"
M_LINE_PRE = "__bim_line_pre"
M_LINE_POST = "__bim_line_post"
M_STR_INDEX = "__bim_str_index"
# 整数溢出（对应解释器 E1012）。三条分开，是为了报错能指出是哪一种运算。
M_OVF_ADD = "__bim_ovf_add"
M_OVF_SUB = "__bim_ovf_sub"
M_OVF_MUL = "__bim_ovf_mul"
BUILTIN_RDATA = {
    M_ORD_EMPTY: "ord 的参数不能是空串\n".encode("utf-8") + b"\0",
    M_CHR_RANGE: "chr 的码点超出范围（0..1114111）\n".encode("utf-8") + b"\0",
    M_DIV_ZERO: "除数为零\n".encode("utf-8") + b"\0",
    M_LINE_PRE: "运行错误（第 ".encode("utf-8") + b"\0",
    M_LINE_POST: " 行）：".encode("utf-8") + b"\0",
    M_STR_INDEX: "字符串下标越界\n".encode("utf-8") + b"\0",
    M_OVF_ADD: "整数溢出：超出 64 位有符号整数范围（加法）\n".encode("utf-8") + b"\0",
    M_OVF_SUB: "整数溢出：超出 64 位有符号整数范围（减法）\n".encode("utf-8") + b"\0",
    M_OVF_MUL: "整数溢出：超出 64 位有符号整数范围（乘法）\n".encode("utf-8") + b"\0",
}


class BuiltinRt:
    def __init__(self, asm, target="win"):
        self.a = asm
        self.target = target

    def emit(self):
        self._write_err()
        self._abort()
        self._int_div()
        self._u8len()
        self._ord()
        self._chr()
        self._int_str()
        self._str_eq()
        self._str_cmp()
        self._str_char()
        self._strcut()

    # ------------------------------------------------------------
    # write_err：把一段缓冲区写到 stderr（自定义约定 R10=buf, R11=len）
    # ------------------------------------------------------------
    def _write_err(self):
        a = self.a
        a.label("__rt_write_err")
        a.push(RBP)
        a.mov_rr(RBP, RSP)
        a.sub_rsp(48)
        if self.target == "linux":
            a.mov_imm32(RDI, 2)                # stderr
            a.mov_rr(RSI, R10)
            a.mov_rr(RDX, R11)
            a.mov_imm32(RAX, 1)                # SYS_WRITE
            a.syscall()
            a.raw(b"\xC9")                     # leave
            a.ret()
        else:
            a.store(R10, RBP, -8)              # buf
            a.store(R11, RBP, -16)             # len
            a.mov_imm32(RCX, -12)              # STD_ERROR_HANDLE
            a.call_rip("GetStdHandle")
            a.mov_rr(RCX, RAX)
            a.load(RDX, RBP, -8)
            a.load(R8, RBP, -16)
            a.lea_mem(R9, RBP, -24)
            a.xor_rr(RAX, RAX)
            a.store(RAX, RSP, 32)              # lpOverlapped = NULL
            a.call_rip("WriteFile")
            a.raw(b"\xC9")                     # leave
            a.ret()

    # ------------------------------------------------------------
    # abort：RCX=消息；若 G_LINE>0 则先输出“运行错误（第 N 行）：”
    # ------------------------------------------------------------
    def _abort(self):
        a = self.a
        a.label("__rt_abort")
        a.push(RBP)
        a.mov_rr(RBP, RSP)
        a.sub_rsp(80)
        a.store(RCX, RBP, -8)                  # 消息
        a.lea_rip(R10, G_SYM)
        a.load(R11, R10, G_LINE)               # 当前行号
        a.store(R11, RBP, -16)
        a.test_rr(R11, R11)
        a.jcc("jle", "__ab_msg")
        # 前缀
        a.lea_rip(R10, M_LINE_PRE)
        a.mov_imm32(R11, len("运行错误（第 ".encode("utf-8")))
        a.call("__rt_write_err")
        # 行号 → 数字 buffer [rbp-48]
        a.load(RCX, RBP, -16)
        a.lea_mem(RDX, RBP, -48)
        a.call("__rt_int_to_str")              # RAX=长度
        a.lea_mem(R10, RBP, -48)
        a.mov_rr(R11, RAX)
        a.call("__rt_write_err")
        # 后缀
        a.lea_rip(R10, M_LINE_POST)
        a.mov_imm32(R11, len(" 行）：".encode("utf-8")))
        a.call("__rt_write_err")
        a.label("__ab_msg")
        # 原消息
        a.load(RCX, RBP, -8)
        a.call("__rt_strlen")                  # RAX=长度
        a.load(R10, RBP, -8)
        a.mov_rr(R11, RAX)
        a.call("__rt_write_err")
        if self.target == "linux":
            from . import linux_rt
            linux_rt.emit_exit_imm(a, 1)
        else:
            a.mov_imm32(RCX, 1)
            a.call_rip("ExitProcess")

    # ------------------------------------------------------------
    # int_div：RCX=a, RDX=b → RAX=floor(a/b)；b=0 走 abort
    # ------------------------------------------------------------
    def _int_div(self):
        a = self.a
        a.label("__rt_int_div")
        a.push(RBP)
        a.mov_rr(RBP, RSP)
        a.sub_rsp(48)
        a.store(RCX, RBP, -8)                  # a
        a.store(RDX, RBP, -16)                 # b
        a.test_rr(RDX, RDX)
        a.jcc("je", "__id_zero")
        a.mov_rr(R8, RDX)                      # R8 = b（先于 cqo，保护除数）
        a.mov_rr(RAX, RCX)                     # 被除数
        a.cqo()
        a.idiv(R8)                             # RAX=截断商, RDX=余数
        a.test_rr(RDX, RDX)
        a.jcc("je", "__id_done")
        a.load(R9, RBP, -8)
        a.load(R10, RBP, -16)
        a.mov_rr(R11, R9)
        a.alu_rr("xor", R11, R10)             # 异号则符号位为 1
        a.jcc("jns", "__id_done")
        a.alu_ri("sub", RAX, 1)               # floor 修正
        a.label("__id_done")
        a.raw(b"\xC9")                         # leave
        a.ret()
        a.label("__id_zero")
        a.lea_rip(RCX, M_DIV_ZERO)
        a.call("__rt_abort")

    # ------------------------------------------------------------
    # u8len：字符数（跳过 UTF-8 continuation byte）
    # ------------------------------------------------------------
    def _u8len(self):
        a = self.a
        a.label("__rt_u8len")
        a.push(RBP)
        a.mov_rr(RBP, RSP)
        a.mov_rr(R10, RCX)                     # p
        a.xor_rr(R11, R11)                     # count
        a.label("__u8_l")
        a.load_byte(R8, R10, 0)
        a.test_rr(R8, R8)
        a.jcc("je", "__u8_d")
        a.mov_rr(R9, R8)
        a.alu_ri("and", R9, 0xC0)
        a.alu_ri("cmp", R9, 0x80)
        a.jcc("je", "__u8_n")                  # continuation：不计数
        a.alu_ri("add", R11, 1)
        a.label("__u8_n")
        a.alu_ri("add", R10, 1)
        a.jmp("__u8_l")
        a.label("__u8_d")
        a.mov_rr(RAX, R11)
        a.raw(b"\xC9")                         # leave
        a.ret()

    # ------------------------------------------------------------
    # ord：首字符码点
    # ------------------------------------------------------------
    def _ord(self):
        a = self.a
        a.label("__rt_ord")
        a.push(RBP)
        a.mov_rr(RBP, RSP)
        a.sub_rsp(16)
        a.store(RCX, RBP, -8)                  # p
        a.load_byte(R8, RCX, 0)                # b0
        a.test_rr(R8, R8)
        a.jcc("je", "__ord_bad")
        a.alu_ri("cmp", R8, 0x80)
        a.jcc("jb", "__ord_one")               # ASCII
        # 多字节前缀分流：RCX=累积 cp，RDX=总字节数，R10=p
        a.mov_rr(R10, RCX)
        a.mov_rr(R9, R8)
        a.alu_ri("and", R9, 0xE0)
        a.alu_ri("cmp", R9, 0xC0)
        a.jcc("jne", "__ord_t3")
        a.mov_rr(RCX, R8)
        a.alu_ri("and", RCX, 0x1F)
        a.mov_imm32(RDX, 2)
        a.jmp("__ord_dec")
        a.label("__ord_t3")
        a.mov_rr(R9, R8)
        a.alu_ri("and", R9, 0xF0)
        a.alu_ri("cmp", R9, 0xE0)
        a.jcc("jne", "__ord_t4")
        a.mov_rr(RCX, R8)
        a.alu_ri("and", RCX, 0x0F)
        a.mov_imm32(RDX, 3)
        a.jmp("__ord_dec")
        a.label("__ord_t4")
        a.mov_rr(R9, R8)
        a.alu_ri("and", R9, 0xF8)
        a.alu_ri("cmp", R9, 0xF0)
        a.jcc("jne", "__ord_one")              # 非法首字节：退回 b0
        a.mov_rr(RCX, R8)
        a.alu_ri("and", RCX, 0x07)
        a.mov_imm32(RDX, 4)
        a.jmp("__ord_dec")
        a.label("__ord_one")
        a.mov_rr(RAX, R8)
        a.jmp("__ord_ret")
        a.label("__ord_bad")
        a.lea_rip(RCX, M_ORD_EMPTY)
        a.call("__rt_abort")
        # 解码循环
        a.label("__ord_dec")
        a.mov_rr(R10, RBP)
        a.load(R10, RBP, -8)                   # p
        a.alu_ri("add", R10, 1)                # &p[1]
        a.mov_rr(R11, RDX)                     # total
        a.mov_rr(RDX, R11)
        a.alu_ri("sub", RDX, 1)                # remaining
        a.label("__ord_dl")
        a.test_rr(RDX, RDX)
        a.jcc("je", "__ord_dd")
        a.load_byte(R8, R10, 0)
        a.mov_rr(R9, R8)
        a.alu_ri("and", R9, 0xC0)
        a.alu_ri("cmp", R9, 0x80)
        a.jcc("jne", "__ord_dbad")             # 非法续字节
        a.shift_imm("shl", RCX, 6)
        a.mov_rr(R9, R8)
        a.alu_ri("and", R9, 0x3F)
        a.alu_rr("or", RCX, R9)
        a.alu_ri("add", R10, 1)
        a.alu_ri("sub", RDX, 1)
        a.jmp("__ord_dl")
        a.label("__ord_dbad")
        a.load(R10, RBP, -8)
        a.load_byte(RAX, R10, 0)
        a.jmp("__ord_ret")
        a.label("__ord_dd")
        a.mov_rr(RAX, RCX)
        a.label("__ord_ret")
        a.raw(b"\xC9")
        a.ret()

    # ------------------------------------------------------------
    # chr：码点 -> UTF-8 字符串
    # ------------------------------------------------------------
    def _chr(self):
        a = self.a
        a.label("__rt_chr")
        a.push(RBP)
        a.mov_rr(RBP, RSP)
        a.sub_rsp(16)
        a.store(RDX, RBP, -8)                  # buf
        a.alu_ri("cmp", RCX, 0)
        a.jcc("jl", "__chr_bad")
        a.mov_imm64(R10, 0x10FFFF)
        a.alu_rr("cmp", RCX, R10)
        a.jcc("jg", "__chr_bad")
        a.mov_rr(RDX, RBP)
        a.load(RDX, RBP, -8)                   # RDX=buf
        a.alu_ri("cmp", RCX, 0x80)
        a.jcc("jb", "__chr_1")
        a.alu_ri("cmp", RCX, 0x800)
        a.jcc("jb", "__chr_2")
        a.alu_ri("cmp", RCX, 0x10000)
        a.jcc("jb", "__chr_3")
        # 4 字节
        a.mov_rr(R8, RCX)
        a.shift_imm("shr", R8, 18)
        a.alu_ri("or", R8, 0xF0)
        a.store_byte(R8, RDX, 0)
        a.mov_rr(R9, RCX)
        a.shift_imm("shr", R9, 12)
        a.alu_ri("and", R9, 0x3F)
        a.alu_ri("or", R9, 0x80)
        a.store_byte(R9, RDX, 1)
        a.mov_rr(R10, RCX)
        a.shift_imm("shr", R10, 6)
        a.alu_ri("and", R10, 0x3F)
        a.alu_ri("or", R10, 0x80)
        a.store_byte(R10, RDX, 2)
        a.mov_rr(R11, RCX)
        a.alu_ri("and", R11, 0x3F)
        a.alu_ri("or", R11, 0x80)
        a.store_byte(R11, RDX, 3)
        a.xor_rr(R8, R8)
        a.store_byte(R8, RDX, 4)
        a.jmp("__chr_done")
        a.label("__chr_3")
        a.mov_rr(R8, RCX)
        a.shift_imm("shr", R8, 12)
        a.alu_ri("or", R8, 0xE0)
        a.store_byte(R8, RDX, 0)
        a.mov_rr(R9, RCX)
        a.shift_imm("shr", R9, 6)
        a.alu_ri("and", R9, 0x3F)
        a.alu_ri("or", R9, 0x80)
        a.store_byte(R9, RDX, 1)
        a.mov_rr(R10, RCX)
        a.alu_ri("and", R10, 0x3F)
        a.alu_ri("or", R10, 0x80)
        a.store_byte(R10, RDX, 2)
        a.xor_rr(R8, R8)
        a.store_byte(R8, RDX, 3)
        a.jmp("__chr_done")
        a.label("__chr_2")
        a.mov_rr(R8, RCX)
        a.shift_imm("shr", R8, 6)
        a.alu_ri("or", R8, 0xC0)
        a.store_byte(R8, RDX, 0)
        a.mov_rr(R9, RCX)
        a.alu_ri("and", R9, 0x3F)
        a.alu_ri("or", R9, 0x80)
        a.store_byte(R9, RDX, 1)
        a.xor_rr(R8, R8)
        a.store_byte(R8, RDX, 2)
        a.jmp("__chr_done")
        a.label("__chr_1")
        a.store_byte(RCX, RDX, 0)
        a.xor_rr(R8, R8)
        a.store_byte(R8, RDX, 1)
        a.label("__chr_done")
        a.mov_rr(RAX, RDX)                     # RAX=buf
        a.jmp("__chr_ret")
        a.label("__chr_bad")
        a.lea_rip(RCX, M_CHR_RANGE)
        a.call("__rt_abort")
        a.label("__chr_ret")
        a.raw(b"\xC9")
        a.ret()

    # ------------------------------------------------------------
    # int(str)：atod 后截断
    # ------------------------------------------------------------
    def _int_str(self):
        a = self.a
        a.label("__rt_int_str")
        a.push(RBP)
        a.mov_rr(RBP, RSP)
        a.sub_rsp(32)
        a.store(RCX, RBP, -8)
        a.call("__rt_atod")                    # RAX=double bits
        a.movq_xmm_rr(XMM0, RAX)
        a.cvttsd2si(RAX, XMM0)
        # cvttsd2si 溢出/NaN 产生 integer-indefinite，对齐解释器返回 0
        a.mov_imm64(R10, 0x8000000000000000)
        a.alu_rr("cmp", RAX, R10)
        a.jcc("jne", "__is_ok")
        a.xor_rr(RAX, RAX)
        a.label("__is_ok")
        a.raw(b"\xC9")
        a.ret()

    # ------------------------------------------------------------
    # str_eq：RCX=str a, RDX=str b -> RAX=1 内容相等 / 0 不等（逐字节，UTF-8）
    # 纯机器码，不依赖外部 strcmp；字符串 ==/!= 必须走内容比较而非指针比较。
    # ------------------------------------------------------------
    def _str_eq(self):
        a = self.a
        a.label("__rt_str_eq")
        a.push(RBP)
        a.mov_rr(RBP, RSP)
        a.mov_rr(R10, RCX)                 # p = a
        a.mov_rr(R11, RDX)                 # q = b
        a.label("__se_l")
        a.load_byte(R8, R10, 0)
        a.load_byte(R9, R11, 0)
        a.alu_rr("cmp", R8, R9)
        a.jcc("jne", "__se_no")
        a.test_rr(R8, R8)
        a.jcc("je", "__se_yes")            # 字节全等且同时到 NUL
        a.alu_ri("add", R10, 1)
        a.alu_ri("add", R11, 1)
        a.jmp("__se_l")
        a.label("__se_yes")
        a.mov_imm32(RAX, 1)
        a.jmp("__se_ret")
        a.label("__se_no")
        a.xor_rr(RAX, RAX)
        a.label("__se_ret")
        a.raw(b"\xC9")
        a.ret()

    # ------------------------------------------------------------
    # str_cmp：RCX=a, RDX=b -> RAX= -1(a<b)/0(相等)/1(a>b)
    # 按字节比较（UTF-8 字节序即码点序），供字符串 < > <= >= 排序比较使用
    # ------------------------------------------------------------
    def _str_cmp(self):
        a = self.a
        a.label("__rt_str_cmp")
        a.push(RBP)
        a.mov_rr(RBP, RSP)
        a.mov_rr(R10, RCX)                 # p = a
        a.mov_rr(R11, RDX)                 # q = b
        a.label("__scmp_loop")
        a.load_byte(R8, R10, 0)
        a.load_byte(R9, R11, 0)
        a.alu_rr("cmp", R8, R9)
        a.jcc("jne", "__scmp_diff")
        a.test_rr(R8, R8)
        a.jcc("je", "__scmp_eq")           # 字节相等且同时到 NUL
        a.alu_ri("add", R10, 1)
        a.alu_ri("add", R11, 1)
        a.jmp("__scmp_loop")
        a.label("__scmp_diff")
        # 5.10.0：必须用 64 位 mov 写 -1；mov eax,-1 会零扩展高 32 位，
        # 使 RAX=0xFFFFFFFF（正数），调用点有符号 setle/setge 会误判。
        a.mov_imm64(RAX, -1)
        a.jcc("jb", "__scmp_ret")          # 无符号 below：a<b -> -1
        a.mov_imm32(RAX, 1)                # 否则 a>b -> 1
        a.jmp("__scmp_ret")
        a.label("__scmp_eq")
        a.xor_rr(RAX, RAX)
        a.label("__scmp_ret")
        a.raw(b"\xC9")                     # leave
        a.ret()

    # ------------------------------------------------------------
    # str_char：RCX=str, RDX=index -> RAX=第 index 个字符的新堆字符串
    # 纯机器码运行时，不依赖宿主；负索引/越界走 abort（对应 E1003）
    # ------------------------------------------------------------
    def _str_char(self):
        a = self.a
        a.label("__rt_str_char")
        a.push(RBP)
        a.mov_rr(RBP, RSP)
        a.push(RBX)
        a.push(RSI)
        a.push(RDI)
        a.sub_rsp(56)                       # push 完 rsp≡8，sub 56(≡8) 后 rsp≡0
        a.store(RCX, RBP, L1)               # src
        a.store(RDX, RBP, L2)               # index
        a.test_rr(RDX, RDX)
        a.jcc("jns", "__sc_pos")            # index >= 0 -> 正常
        # 负索引：index = len(src) + index
        a.load(RCX, RBP, L1)
        a.call("__rt_u8len")                # RAX = n
        a.load(RDX, RBP, L2)
        a.alu_rr("add", RDX, RAX)           # index = n + index
        a.test_rr(RDX, RDX)
        a.jcc("jl", "__sc_bad")             # 仍为负 -> 越界
        a.store(RDX, RBP, L2)
        a.label("__sc_pos")
        a.load(RCX, RBP, L1)                # 恢复 RCX = src
        a.mov_rr(R10, RCX)                  # p = src
        a.xor_rr(R11, R11)                  # cur = 0
        a.label("__sc_loop")
        a.load_byte(R8, R10, 0)             # b = *p
        a.test_rr(R8, R8)
        a.jcc("je", "__sc_bad")             # 到 NUL 仍未命中 -> 越界
        a.mov_rr(R9, R8)
        a.alu_ri("and", R9, 0xC0)
        a.alu_ri("cmp", R9, 0x80)
        a.jcc("je", "__sc_adv")             # 续字节：跳过，不计码点
        # 码点起始：cur == index ?
        a.load(R9, RBP, L2)                 # R9 = index
        a.alu_rr("cmp", R11, R9)
        a.jcc("je", "__sc_found")
        a.alu_ri("add", R11, 1)             # cur++
        a.label("__sc_adv")
        a.alu_ri("add", R10, 1)             # p++
        a.jmp("__sc_loop")
        a.label("__sc_found")
        a.store(R10, RBP, L3)               # target_p = p
        # 由首字节判定该字符的 UTF-8 字节长度
        a.alu_ri("cmp", R8, 0x80)
        a.jcc("jb", "__sc_l1")
        a.mov_rr(R9, R8)
        a.alu_ri("and", R9, 0xE0)
        a.alu_ri("cmp", R9, 0xC0)
        a.jcc("jne", "__sc_t3")
        a.mov_imm32(RBX, 2)
        a.jmp("__sc_lset")
        a.label("__sc_t3")
        a.mov_rr(R9, R8)
        a.alu_ri("and", R9, 0xF0)
        a.alu_ri("cmp", R9, 0xE0)
        a.jcc("jne", "__sc_t4")
        a.mov_imm32(RBX, 3)
        a.jmp("__sc_lset")
        a.label("__sc_t4")
        a.mov_imm32(RBX, 4)
        a.jmp("__sc_lset")
        a.label("__sc_l1")
        a.mov_imm32(RBX, 1)
        a.label("__sc_lset")
        a.store(RBX, RBP, L4)               # clen
        # 分配新字符串：RCX = clen, RDX = TAG_STR
        a.mov_rr(RCX, RBX)
        a.mov_imm32(RDX, TAG_STR)
        a.call("__rt_gc_alloc")             # RAX = 新用户区
        a.store(RAX, RBP, L5)               # newstr
        # 拷贝 clen 字节：RSI=target_p, RDI=newstr, RCX=clen
        a.load(RSI, RBP, L3)
        a.mov_rr(RDI, RAX)
        a.load(RCX, RBP, L4)
        a.rep_movsb()
        # 写 NUL 结尾：newstr[clen] = 0
        a.load(RDI, RBP, L5)
        a.load(R9, RBP, L4)
        a.xor_rr(R8, R8)
        a.store_byte_idx(R8, RDI, R9, 1, 0)
        a.load(RAX, RBP, L5)                # 返回 newstr
        a.jmp("__sc_ret")
        a.label("__sc_bad")
        a.lea_rip(RCX, M_STR_INDEX)
        a.call("__rt_abort")
        a.label("__sc_ret")
        a.add_rsp(56)
        a.pop(RDI)
        a.pop(RSI)
        a.pop(RBX)
        a.pop(RBP)
        a.ret()

    # ------------------------------------------------------------
    # strcut：s[st:ed]，按 UTF-8 码点切片
    # 入口 RCX=源串 RDX=st R8=ed，返回 RAX=托管串
    # 独立例程，自己保存用到的非易失寄存器，调用点按普通 call 处理即可。
    # ------------------------------------------------------------
    def _strcut(self):
        # 5.10.0 码点缓存版：每个字符串首次切片时构建一张码点偏移表（VirtualAlloc
        # 永久块），指针缓存在字符串数据区末尾的 8 字节槽（gc_alloc 已预留并清零）。
        # 表项 int64：table[0]=码点总数，table[1..n]=各码点字节偏移，table[n+1]=字节长度。
        # 构建 O(n) 仅一次，之后所有 strcut 定位 O(1)，消除逐字符切片的 O(n^2)。
        a = self.a
        R12, R13, R14, R15 = (
            REG[k] for k in ("r12", "r13", "r14", "r15"))
        a.label("__rt_strcut")
        a.push(RBP)                       # 入口 rsp≡8，push rbp 后 rsp≡0
        a.mov_rr(RBP, RSP)
        a.push(RBX)                       # 保存本函数占用的全部非易失寄存器
        a.push(R12)
        a.push(R13)
        a.push(R14)
        a.push(R15)
        a.push(RDI)
        a.push(RSI)
        a.sub_rsp(24)                     # 7 个 push 后 rsp≡8，sub24 后 rsp≡0
        # 局部：rbp-64=st rbp-72=ed rbp-80=byte_len rbp-88=table rbp-96=cp_count
        a.store(RDX, RBP, -64)
        a.store(R8, RBP, -72)
        a.mov_rr(R15, RCX)                # 源串 s
        # byte_len = strlen(s)
        a.mov_rr(RCX, R15)
        a.call("__rt_strlen")
        a.store(RAX, RBP, -80)
        # 缓存槽地址 = s + byte_len + 1
        a.mov_rr(RBX, R15)
        a.alu_rr("add", RBX, RAX)
        a.alu_ri("add", RBX, 1)
        a.load(RAX, RBX, 0)               # 已缓存的表？
        a.test_rr(RAX, RAX)
        a.jcc("jne", "__sc_have")

        # ---------- 第一次扫描：统计码点总数 ----------
        a.xor_rr(R12, R12)                # c = 0
        a.mov_rr(RBX, R15)                # p = s
        a.label("__sc_s1l")
        a.load_byte(RAX, RBX, 0)
        a.test_rr(RAX, RAX)
        a.jcc("je", "__sc_s1d")
        a.mov_rr(R10, RAX)
        a.alu_ri("and", R10, 0xC0)
        a.alu_ri("cmp", R10, 0x80)
        a.jcc("je", "__sc_s1c")           # 续字节
        a.alu_ri("add", R12, 1)
        a.label("__sc_s1c")
        a.alu_ri("add", RBX, 1)
        a.jmp("__sc_s1l")
        a.label("__sc_s1d")
        a.store(R12, RBP, -96)            # cp_count
        # 5.10.0 表分配按源串归属区分：
        #   动态串(GC 堆块) -> gc_alloc，阶段2 经字符串缓存槽标记，随串回收；
        #   静态串(.rdata 字面量，find_block 返回 0) -> VirtualAlloc 永久块，
        #   因为字面量整个程序生命周期存活，其码点表也应永久存活。若误用 gc_alloc，
        #   静态串不被 GC 扫描，表会被误回收，槽位悬空，读到被复用的垃圾数据。
        a.mov_rr(RAX, R12)
        a.alu_ri("add", RAX, 2)
        a.shift_imm("shl", RAX, 3)        # 表字节大小
        a.store(RAX, RBP, -104)           # 暂存表字节
        a.mov_rr(RCX, R15)
        a.sub_rsp(32)
        a.call("__rt_find_block")
        a.add_rsp(32)
        a.test_rr(RAX, RAX)
        a.jcc("je", "__sc_perm")
        a.label("__sc_dyn")
        a.load(RCX, RBP, -104)
        a.mov_imm32(RDX, TAG_RAW)
        a.sub_rsp(32)
        a.call("__rt_gc_alloc")
        a.add_rsp(32)
        a.jmp("__sc_alloc_join")
        a.label("__sc_perm")
        a.load(RDX, RBP, -104)
        if self.target == "linux":
            # 5.18.0：ELF 目标下永久表走匿名 mmap，不再引入 VirtualAlloc 导入
            from . import linux_rt
            a.sub_rsp(32)
            linux_rt.emit_anon_mmap(a, RDX, 3)   # PROT_READ|PROT_WRITE
            a.add_rsp(32)
        else:
            a.xor_rr(RCX, RCX)
            a.mov_imm32(R8, MEM_COMMIT_RESERVE)
            a.mov_imm32(R9, PAGE_READWRITE)
            a.sub_rsp(32)
            a.call_rip("VirtualAlloc")
            a.add_rsp(32)
        a.label("__sc_alloc_join")
        a.test_rr(RAX, RAX)
        a.jcc("je", "__sc_oom")
        a.store(RAX, RBP, -88)            # table
        # table[0] = cp_count
        a.load(R10, RBP, -96)
        a.store(R10, RAX, 0)
        # ---------- 第二次扫描：填各码点偏移 ----------
        a.xor_rr(R12, R12)                # c = 0
        a.mov_rr(RBX, R15)                # p = s
        a.label("__sc_fl")
        a.load_byte(RAX, RBX, 0)
        a.test_rr(RAX, RAX)
        a.jcc("je", "__sc_fd")
        a.mov_rr(R10, RAX)
        a.alu_ri("and", R10, 0xC0)
        a.alu_ri("cmp", R10, 0x80)
        a.jcc("je", "__sc_fc")           # 续字节：不记录
        a.mov_rr(RAX, RBX)
        a.alu_rr("sub", RAX, R15)        # 偏移 = p - s
        a.load(R10, RBP, -88)
        a.store_idx(RAX, R10, R12, 8, 8)  # table[c+1]
        a.alu_ri("add", R12, 1)
        a.label("__sc_fc")
        a.alu_ri("add", RBX, 1)
        a.jmp("__sc_fl")
        a.label("__sc_fd")
        # table[cp_count+1] = byte_len
        a.load(R10, RBP, -88)
        a.load(R11, RBP, -80)
        a.load(RAX, RBP, -96)
        a.store_idx(R11, R10, RAX, 8, 8)
        # 缓存槽 = table
        a.mov_rr(RBX, R15)
        a.load(RAX, RBP, -80)
        a.alu_rr("add", RBX, RAX)
        a.alu_ri("add", RBX, 1)
        a.load(RAX, RBP, -88)
        a.store(RAX, RBX, 0)

        # ---------- 统一：取表，clamp，定位 ----------
        a.label("__sc_have")
        a.mov_rr(RBX, R15)
        a.load(RAX, RBP, -80)
        a.alu_rr("add", RBX, RAX)
        a.alu_ri("add", RBX, 1)
        a.load(RAX, RBX, 0)
        a.store(RAX, RBP, -88)            # table
        a.load(R12, RAX, 0)              # cp_count = table[0]
        # clamp st -> R13
        a.load(R13, RBP, -64)
        a.test_rr(R13, R13)
        a.jcc("jge", "__sc_sl")
        a.xor_rr(R13, R13)
        a.label("__sc_sl")
        a.alu_rr("cmp", R13, R12)
        a.jcc("jle", "__sc_sh")
        a.mov_rr(R13, R12)
        a.label("__sc_sh")
        # clamp ed -> R14
        a.load(R14, RBP, -72)
        a.test_rr(R14, R14)
        a.jcc("jge", "__sc_el")
        a.xor_rr(R14, R14)
        a.label("__sc_el")
        a.alu_rr("cmp", R14, R12)
        a.jcc("jle", "__sc_eh")
        a.mov_rr(R14, R12)
        a.label("__sc_eh")
        # p_start = s + table[st+1]
        a.load(R10, RBP, -88)
        a.load_idx(RAX, R10, R13, 8, 8)
        a.mov_rr(R13, R15)
        a.alu_rr("add", R13, RAX)
        # p_end = s + table[ed+1]
        a.load_idx(RAX, R10, R14, 8, 8)
        a.mov_rr(R14, R15)
        a.alu_rr("add", R14, RAX)

        # ---------- 分配结果串并拷贝 ----------
        a.mov_rr(RCX, R14)
        a.alu_rr("sub", RCX, R13)        # 切片字节长度
        a.mov_rr(R12, RCX)               # 保存 len
        a.mov_imm32(RDX, TAG_STR)
        a.sub_rsp(32)
        a.call("__rt_gc_alloc")           # RAX = dst
        a.add_rsp(32)
        a.mov_rr(RSI, R13)
        a.mov_rr(RDI, RAX)
        a.mov_rr(RCX, R12)
        a.rep_movsb()
        a.xor_rr(R11, R11)
        a.store_byte_idx(R11, RAX, R12, 1)
        # RAX = dst，epilogue
        a.add_rsp(24)
        for r in (RSI, RDI, R15, R14, R13, R12, RBX, RBP):
            a.pop(r)
        a.ret()
        a.label("__sc_oom")
        a.call("__rt_abort")
