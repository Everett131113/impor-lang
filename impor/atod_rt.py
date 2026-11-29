# -*- coding: utf-8 -*-
"""Impor 原生 atod 运行时（十进制字符串 -> double，正确舍入 round-to-even）。

复用 dtoa_rt.py 已发射的多精度原语（__mp_zero/set/copy/mul10/add/sub/
cmp/iszero/shl/pow10），本模块只发射 atod 主逻辑，不重复发射原语。

调用约定（Win64）：
  入口 RCX = null 结尾的十进制字符串指针；
  出口 RAX = double 的 64 位表示（bit pattern），调用方按需 movq 入 xmm。

算法（对应 tools/atod_ref.py，机器码友好改写）：
  阶段0 解析 sign/数字/小数点/指数，数字逐位累积进多精度 ACC，得 exp10；
  阶段1 构造 num、den（10 的幂）；
  阶段2 求 E=floor(log2(num/den))，仅用 cmp+shl；
  阶段3 缩放到尾数空间；
  阶段4 二进制长除法（cmp/sub/shl）求 53 位尾数 q 与余数，做 round-to-even；
  阶段5 处理 subnormal/进位/溢出，组装 bits。
"""
from .x64asm import REG
from .dtoa_rt import (
    N, MP_BYTES, LBL_ZERO, LBL_SET, LBL_COPY, LBL_MUL10, LBL_ADD, LBL_SUB,
    LBL_CMP, LBL_ISZERO, LBL_SHL, LBL_POW10)

LBL_ATOD = "__rt_atod"

# 易失寄存器
RAX, RCX, RDX, RSI, RDI = (REG["rax"], REG["rcx"], REG["rdx"],
                           REG["rsi"], REG["rdi"])
R8, R9, R10, R11 = REG["r8"], REG["r9"], REG["r10"], REG["r11"]
# 非易失（atod 主逻辑借用，prologue 保存）
RBX, R12, R13, R14, R15 = (REG["rbx"], REG["r12"], REG["r13"],
                            REG["r14"], REG["r15"])


def _align16(v):
    return (v + 15) & ~15


class AtodLayout:
    def __init__(self):
        self.off = 0
        self.syms = {}

    def take(self, name, size):
        start = -(self.off + size)
        self.off += size
        self.syms[name] = start
        return start

    @property
    def frame_size(self):
        return _align16(self.off)


class AtodRt:
    def __init__(self, asm):
        self.a = asm
        self.layout = AtodLayout()
        self._define_layout()

    def _define_layout(self):
        L = self.layout
        # 5 个多精度数组
        for nm in ("ACC", "DEN", "W", "T1", "T2"):
            L.take(nm, MP_BYTES)
        # 标量槽
        for nm in ("SIGN", "DOTN", "EEXP", "NDIG", "EXP10", "E", "TEXP",
                   "SHIFT", "Q", "IDX", "R", "R2", "DOTFLAG", "ESIGN"):
            L.take(nm, 8)

    def d(self, name):
        return self.layout.syms[name]

    def emit(self):
        self._emit_atod()

    # ---------- 原语调用 helper ----------
    def _mp1(self, fn, arr):
        a = self.a
        a.lea_mem(RDI, REG["rbp"], self.d(arr)); a.call(fn)

    def _mp1_imm(self, fn, arr, valreg_or_imm, imm=None):
        a = self.a
        a.lea_mem(RDI, REG["rbp"], self.d(arr))
        if imm is not None:
            a.mov_imm32(RSI, imm)
        else:
            a.mov_rr(RSI, valreg_or_imm)
        a.call(fn)

    def _mp2(self, fn, a_arr, b_arr):
        a = self.a
        a.lea_mem(RDI, REG["rbp"], self.d(a_arr))
        a.lea_mem(RSI, REG["rbp"], self.d(b_arr)); a.call(fn)

    # ============================================================
    # atod 主逻辑
    # ============================================================
    def _emit_atod(self):
        a = self.a
        rbp = REG["rbp"]; rsp = REG["rsp"]

        a.label(LBL_ATOD)
        a.push(rbp)
        a.mov_rr(rbp, rsp)
        # 保存全部非易失寄存器（含 RDI：本函数经 _mp1/_mp2 使用 RDI，不保存会破坏
        # 调用者在 RDI 中的存活变量）。6 个偶数 push，函数体 rsp 保持 16 对齐。
        for r in (RBX, R12, R13, R14, R15, RDI):
            a.push(r)
        a.sub_rsp(self.layout.frame_size)

        # 先保存入参（任何原语都会破坏 RCX）
        a.mov_rr(RBX, RCX)

        # 初始化标量/数组
        self._mp1(LBL_ZERO, "ACC")
        self._mp1(LBL_ZERO, "DEN")
        for nm in ("SIGN", "DOTN", "EEXP", "NDIG", "EXP10",
                   "DOTFLAG", "ESIGN"):
            a.xor_rr(R10, R10); a.store(R10, rbp, self.d(nm))

        self._emit_parse()
        self._emit_numeric()
        self._emit_return()

    # ============================================================
    # 阶段0：解析
    # ============================================================
    def _emit_parse(self):
        a = self.a
        rbp = REG["rbp"]

        # ---- 跳过前导空白：空格/制表/换行/回车 ----
        a.label("__at_ws")
        a.load_byte(RAX, RBX, 0)
        a.mov_imm32(RCX, 0x20)
        a.alu_rr("cmp", RAX, RCX)
        a.jcc("je", "__at_ws_next")
        a.mov_imm32(RCX, 0x09)
        a.alu_rr("cmp", RAX, RCX)
        a.jcc("je", "__at_ws_next")
        a.mov_imm32(RCX, 0x0A)
        a.alu_rr("cmp", RAX, RCX)
        a.jcc("je", "__at_ws_next")
        a.mov_imm32(RCX, 0x0D)
        a.alu_rr("cmp", RAX, RCX)
        a.jcc("je", "__at_ws_next")
        a.jmp("__at_sign")
        a.label("__at_ws_next")
        a.alu_ri("add", RBX, 1)
        a.jmp("__at_ws")

        # ---- 可选符号 ----
        a.label("__at_sign")
        a.load_byte(RAX, RBX, 0)
        a.mov_imm32(RCX, 0x2D)       # '-'
        a.alu_rr("cmp", RAX, RCX)
        a.jcc("jne", "__at_sign_plus")
        a.mov_imm32(R10, 1); a.store(R10, rbp, self.d("SIGN"))
        a.alu_ri("add", RBX, 1)
        a.jmp("__at_mant")
        a.label("__at_sign_plus")
        a.mov_imm32(RCX, 0x2B)       # '+'
        a.alu_rr("cmp", RAX, RCX)
        a.jcc("jne", "__at_mant")
        a.alu_ri("add", RBX, 1)

        # ---- 尾数循环 ----
        a.label("__at_mant")
        a.load_byte(RAX, RBX, 0)
        a.test_rr(RAX, RAX)
        a.jcc("je", "__at_mant_done")
        # 数字？
        a.mov_rr(RCX, RAX)
        a.alu_ri("sub", RCX, 0x30)
        a.mov_imm32(R10, 9)
        a.alu_rr("cmp", RCX, R10)
        a.jcc("jbe", "__at_mant_digit")
        # 小数点？
        a.mov_imm32(RCX, 0x2E)
        a.alu_rr("cmp", RAX, RCX)
        a.jcc("je", "__at_mant_dot")
        # 指数 e/E？
        a.mov_imm32(RCX, 0x45)
        a.alu_rr("cmp", RAX, RCX)
        a.jcc("je", "__at_exp_entry")
        a.mov_imm32(RCX, 0x65)
        a.alu_rr("cmp", RAX, RCX)
        a.jcc("je", "__at_exp_entry")
        # 其他字符：尾数结束
        a.jmp("__at_mant_done")

        a.label("__at_mant_digit")
        # 先保存 digit（mul10 会破坏 RCX/RSI 等易失）
        a.store(RCX, rbp, self.d("R"))
        # ACC *= 10
        self._mp1(LBL_MUL10, "ACC")
        # T1 = digit，ACC += T1
        a.load(RSI, rbp, self.d("R"))
        self._mp1_imm(LBL_SET, "T1", RSI)
        self._mp2(LBL_ADD, "ACC", "T1")
        a.load(R10, rbp, self.d("NDIG"))
        a.alu_ri("add", R10, 1); a.store(R10, rbp, self.d("NDIG"))
        # 若已见小数点，DOTN++
        a.load(R10, rbp, self.d("DOTFLAG"))
        a.test_rr(R10, R10)
        a.jcc("je", "__at_mant_next")
        a.load(R10, rbp, self.d("DOTN"))
        a.alu_ri("add", R10, 1); a.store(R10, rbp, self.d("DOTN"))
        a.label("__at_mant_next")
        a.alu_ri("add", RBX, 1)
        a.jmp("__at_mant")

        a.label("__at_mant_dot")
        a.mov_imm32(R10, 1); a.store(R10, rbp, self.d("DOTFLAG"))
        a.alu_ri("add", RBX, 1)
        a.jmp("__at_mant")

        a.label("__at_mant_done")
        a.jmp("__at_after")

        # ---- 指数部分 ----
        a.label("__at_exp_entry")
        a.alu_ri("add", RBX, 1)
        a.load_byte(RAX, RBX, 0)
        a.mov_imm32(RCX, 0x2D)
        a.alu_rr("cmp", RAX, RCX)
        a.jcc("jne", "__at_exp_plus")
        a.mov_imm32(R10, 1); a.store(R10, rbp, self.d("ESIGN"))
        a.alu_ri("add", RBX, 1)
        a.jmp("__at_exp_loop")
        a.label("__at_exp_plus")
        a.mov_imm32(RCX, 0x2B)
        a.alu_rr("cmp", RAX, RCX)
        a.jcc("jne", "__at_exp_loop")
        a.alu_ri("add", RBX, 1)

        a.label("__at_exp_loop")
        a.load_byte(RAX, RBX, 0)
        a.mov_rr(RCX, RAX)
        a.alu_ri("sub", RCX, 0x30)
        a.mov_imm32(R10, 9)
        a.alu_rr("cmp", RCX, R10)
        a.jcc("ja", "__at_exp_done")
        # EEXP = EEXP*10 + digit
        a.load(R10, rbp, self.d("EEXP"))
        a.mov_imm32(R11, 10)
        a.imul_rr(R10, R11)
        a.alu_rr("add", R10, RCX)
        a.store(R10, rbp, self.d("EEXP"))
        a.alu_ri("add", RBX, 1)
        a.jmp("__at_exp_loop")
        a.label("__at_exp_done")
        # 指数负号
        a.load(R10, rbp, self.d("ESIGN"))
        a.test_rr(R10, R10)
        a.jcc("je", "__at_after")
        a.load(R10, rbp, self.d("EEXP"))
        a.neg(R10)
        a.store(R10, rbp, self.d("EEXP"))

        # ---- 汇总 EXP10 = EEXP - DOTN ----
        a.label("__at_after")
        a.load(R10, rbp, self.d("EEXP"))
        a.load(R11, rbp, self.d("DOTN"))
        a.alu_rr("sub", R10, R11)
        a.store(R10, rbp, self.d("EXP10"))

    def _emit_numeric(self):
        a = self.a
        self._stage1_num_den()
        self._stage2_find_e()
        self._stage3_scale()
        self._stage4_longdiv()
        self._stage5_assemble()

    def _stage1_num_den(self):
        a = self.a; rbp = REG["rbp"]
        # W = copy(ACC)
        self._mp2(LBL_COPY, "W", "ACC")
        # 按 EXP10 符号分流
        a.load(R10, rbp, self.d("EXP10"))
        a.test_rr(R10, R10)
        a.jcc("js", "__s1_neg")
        # exp >= 0：DEN = 1，W 再 mul10 exp 次
        self._mp1_imm(LBL_SET, "DEN", None, imm=1)
        a.store(R10, rbp, self.d("R2"))
        a.label("__s1_m10l")
        a.load(R10, rbp, self.d("R2"))
        a.test_rr(R10, R10)
        a.jcc("je", "__s1_zerochk")
        self._mp1(LBL_MUL10, "W")
        a.load(R10, rbp, self.d("R2"))
        a.alu_ri("sub", R10, 1); a.store(R10, rbp, self.d("R2"))
        a.jmp("__s1_m10l")
        a.label("__s1_neg")
        # exp < 0：DEN = pow10(-exp)
        a.neg(R10); a.mov_rr(RSI, R10)
        self._mp1_imm(LBL_POW10, "DEN", RSI)
        # 零检测
        a.label("__s1_zerochk")
        self._mp1(LBL_ISZERO, "W")
        a.test_rr(RAX, RAX)
        a.jcc("je", "__s1_nonzero")
        # num == 0：返回 ±0.0
        a.xor_rr(RAX, RAX)
        a.load(R10, rbp, self.d("SIGN"))
        a.test_rr(R10, R10)
        a.jcc("je", "__at_ret")
        a.mov_imm64(RAX, 1 << 63)
        a.jmp("__at_ret")
        a.label("__s1_nonzero")

    def _stage2_find_e(self):
        a = self.a; rbp = REG["rbp"]
        # 比较 num(W) 与 den(DEN)
        self._mp2(LBL_CMP, "W", "DEN")
        a.test_rr(RAX, RAX)
        a.jcc("jl", "__s2_lt")
        # W >= DEN：E = 0
        a.xor_rr(R10, R10); a.store(R10, rbp, self.d("E"))
        a.label("__s2_ge_l")
        self._mp2(LBL_COPY, "T1", "DEN")
        a.load(RSI, rbp, self.d("E"))
        a.alu_ri("add", RSI, 1)            # 移 E+1 位
        self._mp1_imm(LBL_SHL, "T1", RSI)
        self._mp2(LBL_CMP, "T1", "W")
        a.test_rr(RAX, RAX)
        a.jcc("jg", "__s2_done")          # T1 > W：停止
        a.load(R10, rbp, self.d("E"))
        a.alu_ri("add", R10, 1); a.store(R10, rbp, self.d("E"))
        a.jmp("__s2_ge_l")

        a.label("__s2_lt")
        # W < DEN：E = -1
        a.mov_imm64(R10, -1); a.store(R10, rbp, self.d("E"))
        a.label("__s2_lt_l")
        self._mp2(LBL_COPY, "T1", "W")
        a.load(RSI, rbp, self.d("E"))
        a.neg(RSI)                        # 移 -E 位
        self._mp1_imm(LBL_SHL, "T1", RSI)
        self._mp2(LBL_CMP, "T1", "DEN")
        a.test_rr(RAX, RAX)
        a.jcc("jge", "__s2_done")         # T1 >= DEN：停止
        a.load(R10, rbp, self.d("E"))
        a.alu_ri("sub", R10, 1); a.store(R10, rbp, self.d("E"))
        a.jmp("__s2_lt_l")

        a.label("__s2_done")

    def _stage3_scale(self):
        a = self.a; rbp = REG["rbp"]
        # TEXP = max(E, -1022)
        a.load(R10, rbp, self.d("E"))
        a.mov_imm64(R11, -1022)
        a.alu_rr("cmp", R10, R11)
        a.jcc("jge", "__s3_have_te")
        a.mov_rr(R10, R11)
        a.label("__s3_have_te")
        a.store(R10, rbp, self.d("TEXP"))
        # SHIFT = 52 - TEXP
        a.mov_imm32(R11, 52)
        a.alu_rr("sub", R11, R10)
        a.store(R11, rbp, self.d("SHIFT"))
        a.test_rr(R11, R11)
        a.jcc("js", "__s3_neg_shift")
        # shift >= 0：W = num << shift；T2 = copy DEN
        a.mov_rr(RSI, R11)
        self._mp1_imm(LBL_SHL, "W", RSI)
        self._mp2(LBL_COPY, "T2", "DEN")
        a.jmp("__s3_done")
        a.label("__s3_neg_shift")
        # shift < 0：W 保持 num；T2 = DEN << (-shift)
        self._mp2(LBL_COPY, "T2", "DEN")
        a.load(RSI, rbp, self.d("SHIFT"))
        a.neg(RSI)
        self._mp1_imm(LBL_SHL, "T2", RSI)
        a.label("__s3_done")

    def _stage4_longdiv(self):
        a = self.a; rbp = REG["rbp"]
        # Q = 0；IDX = i = 52（从最高位 bit52 到 bit0，共 53 位）
        a.xor_rr(R10, R10); a.store(R10, rbp, self.d("Q"))
        a.mov_imm32(R10, 52); a.store(R10, rbp, self.d("IDX"))

        a.label("__s4_l")
        # T1 = T2 << i
        self._mp2(LBL_COPY, "T1", "T2")
        a.load(RSI, rbp, self.d("IDX"))
        self._mp1_imm(LBL_SHL, "T1", RSI)
        # 比较 W 与 T1
        self._mp2(LBL_CMP, "W", "T1")
        a.test_rr(RAX, RAX)
        a.jcc("js", "__s4_nosub")
        # W >= T1：W -= T1
        self._mp2(LBL_SUB, "W", "T1")
        # Q |= (1 << i)
        a.load(R10, rbp, self.d("IDX"))
        a.mov_rr(RCX, R10)
        a.mov_imm32(R11, 1); a.shift_cl("shl", R11)
        a.load(R10, rbp, self.d("Q"))
        a.alu_rr("add", R10, R11); a.store(R10, rbp, self.d("Q"))
        a.label("__s4_nosub")
        # i--，i >= 0 继续
        a.load(R10, rbp, self.d("IDX"))
        a.alu_ri("sub", R10, 1); a.store(R10, rbp, self.d("IDX"))
        a.jcc("jns", "__s4_l")

        # 此时 W = 余数 r。先 W = 2*r
        a.mov_imm32(RSI, 1); self._mp1_imm(LBL_SHL, "W", RSI)
        # 舍入：比较 2*r 与 T2
        self._mp2(LBL_CMP, "W", "T2")
        a.test_rr(RAX, RAX)
        a.jcc("jg", "__s4_round")       # 2r > T2：进位
        a.jcc("jl", "__s4_noround")     # 2r < T2：不进位
        # 2r == T2：Q 奇数才进位
        a.load(R10, rbp, self.d("Q"))
        a.alu_ri("and", R10, 1)
        a.test_rr(R10, R10)
        a.jcc("je", "__s4_noround")
        a.label("__s4_round")
        a.load(R10, rbp, self.d("Q"))
        a.alu_ri("add", R10, 1); a.store(R10, rbp, self.d("Q"))
        a.label("__s4_noround")

    def _stage5_assemble(self):
        a = self.a; rbp = REG["rbp"]

        # ---- Q >= 2^53 的尾数进位 ----
        a.load(R10, rbp, self.d("Q"))
        a.mov_imm32(R11, 1); a.mov_imm32(RCX, 53); a.shift_cl("shl", R11)
        a.alu_rr("cmp", R10, R11)
        a.jcc("jb", "__s5_no_carry")
        # Q = 2^52
        a.mov_imm32(R10, 1); a.mov_imm32(RCX, 52); a.shift_cl("shl", R10)
        a.store(R10, rbp, self.d("Q"))
        # 按 TEXP 区分
        a.load(R10, rbp, self.d("TEXP"))
        a.mov_imm64(R11, -1022)
        a.alu_rr("cmp", R10, R11)
        a.jcc("jne", "__s5_te_inc")
        a.mov_imm64(R10, -1021); a.store(R10, rbp, self.d("TEXP"))
        a.jmp("__s5_no_carry")
        a.label("__s5_te_inc")
        a.load(R10, rbp, self.d("TEXP"))
        a.alu_ri("add", R10, 1); a.store(R10, rbp, self.d("TEXP"))
        a.label("__s5_no_carry")

        # ---- TEXP > 1023：inf ----
        a.load(R10, rbp, self.d("TEXP"))
        a.mov_imm32(R11, 1023)
        a.alu_rr("cmp", R10, R11)
        a.jcc("jle", "__s5_finite")
        a.mov_imm64(RAX, 0x7FF0000000000000)
        a.jmp("__s5_apply_sign")
        a.label("__s5_finite")

        # ---- subnormal：TEXP == -1022 且 Q < 2^52 ----
        a.load(R10, rbp, self.d("TEXP"))
        a.mov_imm64(R11, -1022)
        a.alu_rr("cmp", R10, R11)
        a.jcc("jne", "__s5_normal")
        a.load(R10, rbp, self.d("Q"))
        a.mov_imm32(R11, 1); a.mov_imm32(RCX, 52); a.shift_cl("shl", R11)
        a.alu_rr("cmp", R10, R11)
        a.jcc("jae", "__s5_normal")
        a.load(RAX, rbp, self.d("Q"))
        a.jmp("__s5_apply_sign")
        a.label("__s5_normal")

        # ---- normal：bits = (ef<<52) | (Q & mask) ----
        a.load(R10, rbp, self.d("TEXP"))
        a.alu_ri("add", R10, 1023)
        a.mov_imm32(RCX, 52); a.shift_cl("shl", R10)
        a.load(R11, rbp, self.d("Q"))
        a.mov_imm64(R9, (1 << 52) - 1)
        a.alu_rr("and", R11, R9)
        a.alu_rr("or", R10, R11)
        a.mov_rr(RAX, R10)

        # ---- 符号位 ----
        a.label("__s5_apply_sign")
        a.load(R10, rbp, self.d("SIGN"))
        a.test_rr(R10, R10)
        a.jcc("je", "__s5_ret")
        a.mov_imm64(R11, 1 << 63)
        a.alu_rr("or", RAX, R11)
        a.label("__s5_ret")
        a.jmp("__at_ret")

    def _emit_return(self):
        a = self.a
        rbp = REG["rbp"]
        a.label("__at_ret")
        a.add_rsp(self.layout.frame_size)
        for r in (RDI, R15, R14, R13, R12, RBX):
            a.pop(r)
        a.pop(rbp)
        a.ret()
