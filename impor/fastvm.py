"""Impor 快速循环虚拟机（纯 Python 侧的装载器 + 代码生成）

第二轮加速：解释器在编译快速计划时，如果发现循环体是纯算术（没有字符串、没有
`/ %`），就不生成 Python 源码，而是把这段循环翻成一张线性指令表，交给
impor/fastvm.c 编出来的 DLL 一次跑完 N 圈。循环体里 `x = add(t, k)` 这类
「纯算术单 return」的小函数会被就地内联成同样的指令，不再付一次 Python 调用。

几条硬约束（都为了「功能一个字没改」）：
  - DLL 只在首次使用时编译一次，缓存在 ~/.impor/fastvm/ 下；编译失败、加载失败、
    机器没装编译器，一律返回 None，调用方无缝退回现有 Python 快速路径；
  - 溢出语义照旧：C 侧停在出错的那条指令上，把下标交回来，Python 侧用当初那个
    表达式节点的行号/列号抛 E1012（文案、码位与树遍历完全相同）；出错指令在
    被内联的函数里时，还会补一帧 ``-> 函数名（第 N 行）``，与 _fast_def 的
    异常路径一致；
  - 退出后循环变量的值与 while 版本一致（第一个越过界的值）；
  - 只接计数循环（`while i < N { …; i = i + 1 }`），其余形状不动。
"""

import ctypes
import os
import subprocess
import threading

__all__ = ["available", "Program", "build_program", "compile_loop"]

VM_VERSION = 1

OP_MOV_IMM = 0
OP_MOV_REG = 1
OP_ADD = 2
OP_SUB = 3
OP_MUL = 4

_BINOPS = {"+": OP_ADD, "-": OP_SUB, "*": OP_MUL}

_lock = threading.Lock()
_lib = None
_failed = False


class _Ins(ctypes.Structure):
    _fields_ = [("op", ctypes.c_int32),
                ("dst", ctypes.c_int32),
                ("s1", ctypes.c_int32),
                ("s2", ctypes.c_int32)]


def _cache_dir():
    base = os.environ.get("IMPOR_HOME") or os.path.join(os.path.expanduser("~"), ".impor")
    return os.path.join(base, "fastvm")


def _dll_name():
    return ("fastvm64_%d.dll" if os.name == "nt" else "fastvm64_%d.so") % VM_VERSION


def _build_dll():
    """拿出可用的共享库路径（必要时编译一次）；失败返回 None（不抛异常）。

    注意：`from . import cli` 本身要 220 ms（cli 的模块级 import 很重），
    所以只在「确实需要编译」时才拉它，日常走缓存这条路完全不碰 cli。
    """
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fastvm.c")
    if not os.path.isfile(src):
        return None
    out_dir = _cache_dir()
    out = os.path.join(out_dir, _dll_name())
    try:
        if os.path.isfile(out) and os.path.getmtime(out) >= os.path.getmtime(src):
            return out
    except OSError:
        pass

    from . import cli
    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError:
        return None
    cc, kind, opt = cli._resolve_build_cc(None, cli._find_tcc(), 3)
    if not cc:
        return None
    cmd = cli._cc_build_cmd(cc, kind, src, out, opt, lib=True)
    try:
        # 编译器在中文 Windows 下吐 GBK，按字节收，免得编码异常毁掉整次装载
        p = subprocess.run(cmd, capture_output=True, timeout=90, env=cli._cc_env(cc))
    except Exception:
        return None
    if p.returncode != 0 or not os.path.isfile(out):
        return None
    return out


def available():
    """返回已装载的 DLL 句柄；不可用返回 None（结果缓存，失败只试一次）。

    设 `IMPOR_NO_FASTVM=1` 可以整段关掉这条加速，退回纯 Python 快速计划
    （排查「到底是不是虚拟机的问题」时用）。
    """
    global _lib, _failed
    if _lib is not None:
        return _lib
    if _failed:
        return None
    if os.environ.get("IMPOR_NO_FASTVM"):
        _failed = True
        return None
    with _lock:
        if _lib is not None:
            return _lib
        if _failed:
            return None
        try:
            path = _build_dll()
            if not path:
                _failed = True
                return None
            lib = ctypes.CDLL(path)
            lib.fastvm_version.restype = ctypes.c_int
            lib.fastvm_run.restype = ctypes.c_int
            lib.fastvm_run.argtypes = [
                ctypes.POINTER(ctypes.c_int64), ctypes.c_int32,
                ctypes.POINTER(_Ins), ctypes.c_int32,
                ctypes.POINTER(ctypes.c_int64), ctypes.c_int32,
                ctypes.c_int32, ctypes.c_int64, ctypes.c_int64, ctypes.c_int32,
                ctypes.POINTER(ctypes.c_int64),
            ]
            if lib.fastvm_version() != VM_VERSION:
                _failed = True
                return None
            _lib = lib
            return lib
        except Exception:
            _failed = True
            return None


class Program(object):
    """一段编译好的计数循环：寄存器布局 + 指令表 + 每条指令的出错位置。"""

    __slots__ = ("code", "imm", "nregs", "lv", "step", "names", "nodes",
                 "_ct_code", "_ct_imm")

    def __init__(self, code, imm, nregs, lv, step, names, nodes):
        self.code = code          # list[(op, dst, s1, s2)]，寄存器下标全是绝对值
        self.imm = imm            # list[int] 立即数池
        self.nregs = nregs
        self.lv = lv              # 循环变量所在的寄存器
        self.step = step          # 1 / -1
        self.names = names        # 寄存器下标 -> Impor 变量名（只含真变量，临时量不在内）
        self.nodes = nodes        # 指令下标 -> (表达式节点, 调用帧信息或 None)
        self._ct_code = None
        self._ct_imm = None

    # ---- 运行时 -------------------------------------------------------
    def _arrays(self):
        if self._ct_code is None:
            n = len(self.code)
            code = (_Ins * n)()
            for i, (op, dst, s1, s2) in enumerate(self.code):
                code[i].op = op
                code[i].dst = dst
                code[i].s1 = s1
                code[i].s2 = s2
            self._ct_code = code
            m = max(1, len(self.imm))
            imm = (ctypes.c_int64 * m)()
            for i, v in enumerate(self.imm):
                imm[i] = v
            self._ct_imm = imm
        return self._ct_code, self._ct_imm

    def run(self, regs_in, start, stop):
        """跑一段。返回 (regs, iters, err_ins)；err_ins 为 None 表示正常跑完。"""
        lib = available()
        if lib is None:
            raise RuntimeError("fastvm unavailable")
        regs = (ctypes.c_int64 * max(1, self.nregs))(*regs_in)
        code, imm = self._arrays()
        iters = ctypes.c_int64(0)
        rc = lib.fastvm_run(regs, self.nregs, code, len(self.code),
                            imm, len(self.imm), self.lv, start, stop,
                            1 if self.step > 0 else -1, ctypes.byref(iters))
        return list(regs), iters.value, (None if rc == 0 else rc - 1)


def build_program(node, counting, names, cals=None):
    """把一个计数循环节点翻成 Program；形状不吃就返回 None。

    node   -- While 节点（只用到 body）
    counting -- interpreter._counting() 的结果
    names  -- 本次循环里出现的所有变量名（决定寄存器布局）
    cals   -- {函数名: {"expr","params","name"}}，循环体里要内联的小函数
    """
    from .interpreter import BinOp, Num, Var, Assign, Call

    cals = cals or {}
    reg = {v: i for i, v in enumerate(sorted(names))}
    lv = reg[counting["var"]]
    code = []
    imm = []
    nodes = []
    next_reg = [len(reg)]

    def new_reg():
        r = next_reg[0]
        next_reg[0] = r + 1
        return r

    def emit_reg(e, vmap, frame):
        """把表达式算进一个寄存器并返回它的下标；不可编译返回 None。"""
        tp = type(e)
        if tp is Var:
            return vmap.get(e.name)
        if tp is Num:
            if type(e.val) is not int or not (-2 ** 63 <= e.val < 2 ** 63):
                return None
            imm.append(e.val)
            dst = new_reg()
            code.append((OP_MOV_IMM, dst, len(imm) - 1, 0))
            nodes.append((e, frame))
            return dst
        if tp is BinOp:
            op = _BINOPS.get(e.op)
            if op is None:
                return None
            a = emit_reg(e.left, vmap, frame)
            b = emit_reg(e.right, vmap, frame)
            if a is None or b is None:
                return None
            dst = new_reg()
            code.append((op, dst, a, b))
            nodes.append((e, frame))
            return dst
        return None

    for st in node.body[:-1]:
        if type(st) is not Assign:
            return None
        dst = None
        ex = st.expr
        if type(ex) is Call and type(ex.callee) is Var:
            info = cals.get(ex.callee.name)
            if info is None or len(info["params"]) != len(ex.args):
                return None
            argregs = []
            for a in ex.args:
                r = emit_reg(a, reg, None)
                if r is None:
                    return None
                argregs.append(r)
            # 内联：形参直接绑到实参寄存器上，失败时能还原出调用帧的局部变量
            pvmap = {p: r for p, r in zip(info["params"], argregs)}
            frame = (info["name"], getattr(st, "lineno", 0), argregs, info["params"])
            dst = emit_reg(info["expr"], pvmap, frame)
        else:
            dst = emit_reg(ex, reg, None)
        if dst is None:
            return None
        if dst != reg.get(st.name):
            if st.name not in reg:
                return None
            code.append((OP_MOV_REG, reg[st.name], dst, 0))
            nodes.append((ex, None))

    if not code:
        return None
    return Program(code, imm, next_reg[0], lv,
                   1 if not counting["desc"] else -1,
                   {i: v for v, i in reg.items()}, nodes)


def compile_loop(node, counting, names, cals=None, key=None):
    """带缓存的入口：同一节点、同一批被调函数只翻一次。

    key 里带被调闭包的身份，换一次运行（闭包是新对象）就得重翻，不能沿用旧
    指令表——这里必须「失配就重翻」，早期写成「失配就返回 None」会让同一份
    AST 第二次以后永久退回 Python 路径。
    """
    cache = getattr(node, "_fastvm_prog", None)
    if cache is not None and cache[0] == key:
        return cache[1]
    try:
        prog = build_program(node, counting, names, cals)
    except Exception:
        prog = None
    node._fastvm_prog = (key, prog)
    return prog