# -*- coding: utf-8 -*-
"""IR 优化 pass（4.7.0）：常量折叠 / 死代码消除 / 循环不变量外提。

为什么在 IR 上做而不是 AST：AST 的求值顺序里藏着副作用（`f() + g()` 谁先谁后
在 Python 语义下不保证从左到右的副作用顺序可交换），而 IR 已经是显式的三地址码：
每条指令的读写集合是清楚的，优化可以在「不改变可见行为」的前提下做。

三项 pass 的分工（都只做**可证明安全**的形态，宁少不多）：

  1. 常量折叠：`BINOP dst, op, Lit, Lit` → `CONST dst, v`。只在结果能落在
     int64 内、且不涉及除零时折叠 —— 否则保留原指令，让运行时的 E1012 照常报。
     `JUMP_IF_FALSE Lit, L` 也按真值简化成「删除」或「无条件跳转」。

  2. 死代码消除：删除「目的量在全函数从未被读」的 `CONST` 与 `MOVE`。
     这两类没有副作用、也不会抛错，删掉最安全；算术类即使结果没人用也可能抛
     溢出/除零，所以**不删**（宁可留一条无用指令，也不改错误行为）。
     另外删掉「JUMP 到下一条 LABEL」的空跳转。

  3. 循环不变量外提：识别 `LABEL L ... JUMP L` 的回边区间，把区间内
     「读取一个在循环内从未被写的名字」的 `LOAD`、以及常量 `CONST` 提到循环前。
     `LOAD` 一定会成功或一定在第一次迭代抛错，外提与内联的可见行为一致。

优化是按函数做的，纯结构化改写，不新增指令种类；因此 IR 求值器、cir、对拍
三端不需要任何新分支。
"""
import re

from . import ir as _ir

_TEMP_RE = re.compile(r"^t\d+$")
UNROLL_LIMIT = 8          # 完全展开只处理 trip count ≤ 8 的规范循环，避免代码膨胀


class _None(object):
    pass


_NONE = _None()

ARITH = {"+", "-", "*", "/", "//", "%", "**"}
CMP = {"==", "!=", "<", ">", "<=", ">="}
LOGIC = {"and", "or"}
INT64_MIN = -(2 ** 63)
INT64_MAX = 2 ** 63 - 1


class OptStats(object):
    __slots__ = ("folded", "dead", "hoisted", "jumps", "peep", "prop",
                 "unroll", "before", "after")

    def __init__(self):
        self.folded = 0
        self.dead = 0
        self.hoisted = 0
        self.jumps = 0
        self.peep = 0
        self.prop = 0
        self.unroll = 0
        self.before = 0
        self.after = 0

    def __repr__(self):
        return ("folded=%d dead=%d hoisted=%d jumps=%d peep=%d prop=%d "
                "unroll=%d (%d→%d)"
                % (self.folded, self.dead, self.hoisted, self.jumps,
                   self.peep, self.prop, self.unroll, self.before, self.after))


def _lit(x):
    return x if isinstance(x, _ir.Lit) else None


def _fold(op, a, b):
    """折叠二元运算；不可折叠（除零 / 越 int64 / 非字面量）返回 _NONE。"""
    if isinstance(a, bool) or isinstance(b, bool):
        if op in LOGIC:
            return (a and b) if op == "and" else (a or b)
        if op in CMP and type(a) is type(b):
            try:
                return {">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b,
                        "==": a == b, "!=": a != b}[op]
            except KeyError:
                return _NONE
    if op in ARITH:
        if not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
            if op == "+" and isinstance(a, str) and isinstance(b, str):
                return a + b
            return _NONE
        try:
            if op == "+":
                r = a + b
            elif op == "-":
                r = a - b
            elif op == "*":
                r = a * b
            elif op == "/":
                r = a / b
            elif op == "//":
                r = a // b
            elif op == "%":
                r = a % b
            elif op == "**":
                if isinstance(b, float) or (isinstance(b, int) and b > 4096):
                    return _NONE
                r = a ** b
            else:
                return _NONE
        except (ZeroDivisionError, OverflowError, ValueError, TypeError):
            return _NONE
        if isinstance(r, int) and not isinstance(r, bool):
            if r < INT64_MIN or r > INT64_MAX:
                return _NONE      # 让运行时的 E1012 照常报，不静默折叠成大数
        return r
    if op in CMP:
        try:
            return {">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b,
                    "==": a == b, "!=": a != b}[op]
        except (KeyError, TypeError):
            return _NONE
    return _NONE


def _srcs(ins):
    """这条指令读取了哪些名字（dst 不算）。不认识的一律保守当作「读全部」。"""
    op, a = ins.op, ins.args
    if op in ("CONST", "LABEL", "JUMP", "TRY_BEGIN", "TRY_END", "CATCH_BEGIN",
              "CATCH_END", "TRY_CLOSE", "RETHROW"):
        if op == "TRY_BEGIN":
            return set()      # 三个参数都是标签
        if op == "TRY_CLOSE":
            return {a[1]} if len(a) > 1 and isinstance(a[1], str) else set()
        return set()
    if op == "LOAD":
        return {a[1]}
    if op == "MOVE":
        return {a[1]}
    if op == "BINOP":
        return {x for x in (a[2], a[3]) if isinstance(x, str)}
    if op == "UNOP":
        return {a[2]} if isinstance(a[2], str) else set()
    if op == "STORE":
        return {a[2]} if isinstance(a[2], str) else set()
    if op == "JUMP_IF_FALSE":
        return {a[0]} if isinstance(a[0], str) else set()
    if op == "ASSERT":
        return {a[0]} if isinstance(a[0], str) else set()
    if op == "RETURN":
        return {a[0]} if isinstance(a[0], str) else set()
    if op == "PRINT":
        return {x for x in a if isinstance(x, str)}
    return {x for x in a if isinstance(x, str)}


def _defined(ins):
    """这条指令定义了哪些名字（临时量 / 变量）。"""
    op, a = ins.op, ins.args
    if op in ("CONST", "LOAD", "MOVE", "BINOP", "UNOP", "CALL", "LIST", "DICT",
              "INDEX", "SLICE", "TOSTR", "CONCAT", "ITER", "ITER_NEXT",
              "ERR_MATCH", "NEW", "GETATTR", "CALLMETHOD", "SUPERCALL"):
        return {a[0]}
    if op == "STORE":
        return {a[0]}
    return set()


def _has_side_effect(ins):
    """有副作用的指令：即使结果没人用也不能删。"""
    return ins.op not in ("CONST", "MOVE", "LOAD")


def _fold_body(body, st):
    """常量折叠 + 条件跳转简化，保持指令顺序。"""
    out = []
    consts = {}
    for ins in body:
        op = ins.op
        if op == "BINOP" and len(ins.args) == 4:
            dst, bop, l, r = ins.args
            lv = consts.get(l, l) if isinstance(l, str) else l
            rv = consts.get(r, r) if isinstance(r, str) else r
            ll, rr = _lit(lv), _lit(rv)
            if ll is not None and rr is not None:
                v = _fold(bop, ll.value, rr.value)
                if v is not _NONE:
                    ins = _ir.Instr("CONST", (dst, _ir.Lit(v)), ins.lineno)
                    st.folded += 1
                    consts[dst] = _ir.Lit(v)
                    out.append(ins)
                    continue
        if op == "UNOP" and len(ins.args) == 3:
            dst, uop, x = ins.args
            xv = consts.get(x, x) if isinstance(x, str) else x
            xl = _lit(xv)
            if xl is not None:
                if uop == "-" and isinstance(xl.value, (int, float)):
                    v = -xl.value
                elif uop == "not":
                    v = not xl.value
                elif uop == "+" and isinstance(xl.value, (int, float)):
                    v = xl.value
                else:
                    v = _NONE
                if v is not _NONE and not (isinstance(v, int) and
                                           not isinstance(v, bool) and
                                           (v < INT64_MIN or v > INT64_MAX)):
                    ins = _ir.Instr("CONST", (dst, _ir.Lit(v)), ins.lineno)
                    st.folded += 1
                    consts[dst] = _ir.Lit(v)
                    out.append(ins)
                    continue
        if op == "JUMP_IF_FALSE" and len(ins.args) == 2 and isinstance(ins.args[0], _ir.Lit):
            truth = bool(ins.args[0].value)
            if truth:
                st.jumps += 1
                continue                    # 恒真：不跳，直接去掉
            out.append(_ir.Instr("JUMP", (ins.args[1],), ins.lineno))
            st.jumps += 1
            continue
        if op == "CONST" and len(ins.args) == 2 and _lit(ins.args[1]) is not None:
            consts[ins.args[0]] = ins.args[1]
        else:
            for d in _defined(ins):
                consts.pop(d, None)
        out.append(ins)
    return out


def _dead_body(body, st):
    """删「从未被读」的 CONST/MOVE，以及跳到下一条的空 JUMP。"""
    used = set()
    for ins in body:
        used |= _srcs(ins)
    out = []
    for i, ins in enumerate(body):
        if ins.op in ("CONST", "MOVE") and ins.args and ins.args[0] not in used:
            st.dead += 1
            continue
        if ins.op == "JUMP" and i + 1 < len(body) and body[i + 1].op == "LABEL" \
                and body[i + 1].args[0] == ins.args[0]:
            st.dead += 1
            continue
        out.append(ins)
    return out


# 控制流屏障：这些指令之后直线环境失效，清空传播 env（保守保证安全）
_BARRIER = frozenset({
    "LABEL", "JUMP", "JUMP_IF_FALSE", "RAISE", "TRY_BEGIN", "TRY_END",
    "CATCH_BEGIN", "CATCH_END", "TRY_CLOSE", "RETHROW"})

# 各指令中“读取操作数”所在的参数索引（定义位、操作符、标签不在内）
_READ_FIXED = {
    "LOAD": (1,), "MOVE": (1,), "BINOP": (2, 3), "UNOP": (2,),
    "STORE": (2,), "JUMP_IF_FALSE": (0,), "ASSERT": (0,), "RETURN": (0,),
    "INDEX": (1, 2), "SLICE": (1, 2, 3, 4), "TOSTR": (1,), "ITER": (1,),
    "ITER_NEXT": (1,), "GETATTR": (1,), "SETATTR": (0, 2),
    "SETINDEX": (0, 1, 2), "RAISE": (1,)}
_READ_TAIL = {"PRINT": 0, "LIST": 1, "DICT": 1, "CONCAT": 1,
              "CALL": 2, "NEW": 2, "SUPERCALL": 3}


def _read_slots(ins):
    op, n = ins.op, len(ins.args)
    if op in _READ_FIXED:
        return _READ_FIXED[op]
    if op == "CALLMETHOD":
        return (1,) + tuple(range(3, n))
    if op in _READ_TAIL:
        start = _READ_TAIL[op]
        return tuple(range(start, n))
    return ()


def _prop_body(body, st):
    """复写 / 常量传播：仅在控制流屏障之间的直线代码块内做替换，可证明安全。"""
    env = {}
    out = []
    for ins in body:
        op = ins.op
        slots = _read_slots(ins)
        new_args = list(ins.args)
        if slots:
            for s in slots:
                v = new_args[s]
                if isinstance(v, str) and v in env:
                    new_args[s] = env[v]
                    st.prop += 1
        new_ins = _ir.Instr(op, tuple(new_args), ins.lineno,
                            synthetic=getattr(ins, "synthetic", False))

        if op == "CONST":
            dst = new_args[0]
            lit = new_args[1]
            if isinstance(lit, _ir.Lit):
                env[dst] = lit
            else:
                env.pop(dst, None)
        elif op in ("MOVE", "LOAD"):
            dst, src = new_args[0], new_args[1]
            if isinstance(src, _ir.Lit):
                env[dst] = src
            elif isinstance(src, str) and src != dst:
                env[dst] = src
            else:
                env.pop(dst, None)
        elif op == "STORE":
            # 修改变量 target：失效 target 本身及所有从它读出的复写
            target = new_args[0]
            env.pop(target, None)
            for k in [k for k in env if env[k] == target]:
                env.pop(k, None)
        else:
            for d in _defined(ins):
                env.pop(d, None)
        out.append(new_ins)
        if op in _BARRIER:
            env = {}
    return out


def _is_int(v, val):
    return (isinstance(v, _ir.Lit) and isinstance(v.value, int)
            and not isinstance(v.value, bool) and v.value == val)


def _algebra_identity(ins):
    dst, op, l, r = ins.args
    if op in ("+", "-") and _is_int(r, 0):
        return _ir.Instr("MOVE", (dst, l), ins.lineno)
    if op == "+" and _is_int(l, 0):
        return _ir.Instr("MOVE", (dst, r), ins.lineno)
    if op == "*" and _is_int(r, 1):
        return _ir.Instr("MOVE", (dst, l), ins.lineno)
    if op == "*" and _is_int(l, 1):
        return _ir.Instr("MOVE", (dst, r), ins.lineno)
    if op == "*" and _is_int(r, 0):
        return _ir.Instr("CONST", (dst, _ir.Lit(0)), ins.lineno)
    if op == "*" and _is_int(l, 0):
        return _ir.Instr("CONST", (dst, _ir.Lit(0)), ins.lineno)
    return None


def _peephole_body(body, st):
    """窥孔：删自赋值 MOVE，做整数代数恒等简化。"""
    out = []
    for ins in body:
        if ins.op == "MOVE" and len(ins.args) == 2 \
                and ins.args[0] == ins.args[1]:
            st.peep += 1
            continue
        if ins.op == "BINOP" and len(ins.args) == 4:
            r = _algebra_identity(ins)
            if r is not None:
                out.append(r)
                st.peep += 1
                continue
        out.append(ins)
    return out


def _loops(body):
    """返回所有回边区间的 (label_idx, back_jump_idx, label_name)。"""
    labels = {}
    for i, ins in enumerate(body):
        if ins.op == "LABEL":
            labels[ins.args[0]] = i
    out = []
    for j, ins in enumerate(body):
        if ins.op == "JUMP" and ins.args[0] in labels and labels[ins.args[0]] < j:
            i = labels[ins.args[0]]
            # 只取最内层：区间内不得再含同标签的 LABEL
            if not any(body[k].op == "LABEL" and body[k].args[0] == ins.args[0]
                       for k in range(i + 1, j)):
                out.append((i, j, ins.args[0]))
    return out


def _outer_only(loops):
    """只保留互不重叠的区间，避免嵌套循环外提后索引错位。"""
    out = []
    for t in sorted(loops, key=lambda x: x[0]):
        if all(t[1] <= i2 or t[0] >= j2 for (i2, j2, _n) in out):
            out.append(t)
    return out


def _hoist_body(body, st):
    """把循环里「读循环外变量」的 LOAD 与常量 CONST 提到循环前。"""
    loops = _outer_only(_loops(body))
    if not loops:
        return body
    # 从最外层开始处理会打乱索引，这里按起点从后往前处理（不影响前面的区间）
    for (i, j, name) in sorted(loops, key=lambda t: -t[0]):
        written = set()
        for k in range(i + 1, j):
            written |= _defined(body[k])
        hoist, keep = [], []
        in_loop = body[i + 1:j]
        defs = {}
        for ins in in_loop:
            for d in _defined(ins):
                defs[d] = defs.get(d, 0) + 1
        for ins in in_loop:
            if ins.op == "LOAD" and len(ins.args) == 2:
                dst, src = ins.args
                if isinstance(src, str) and src not in written and defs.get(dst) == 1:
                    hoist.append(ins)
                    st.hoisted += 1
                    continue
            if ins.op == "CONST" and len(ins.args) == 2 and defs.get(ins.args[0]) == 1:
                hoist.append(ins)
                st.hoisted += 1
                continue
            keep.append(ins)
        body = body[:i] + hoist + [body[i]] + keep + body[j:]
    return body


def _is_temp(s):
    return isinstance(s, str) and bool(_TEMP_RE.match(s))


def _as_int_lit(x):
    """非布尔整数字面量返回其 int 值，否则 None。"""
    if isinstance(x, _ir.Lit) and isinstance(x.value, int) \
            and not isinstance(x.value, bool):
        return x.value
    return None


def _trace_var(body, lo, hi, name):
    """把 LOAD 临时量追溯到真正的变量名；非临时量原样返回，找不到返回 None。"""
    if not _is_temp(name):
        return name
    for k in range(lo, hi):
        ins = body[k]
        if ins.op == "LOAD" and len(ins.args) == 2 and ins.args[0] == name:
            return ins.args[1]
    return None


def _canonical_loop(body, li, lj):
    """解析规范计数循环；不满足严格形态返回 None。

    不依赖指令的固定位置（归纳更新可能在 body 任意处），而是先定位条件、归纳
    更新两类「骨架」指令并标记 skip，其余指令构成纯 body。要求：
      条件唯一：一条比较 BINOP（dst 被唯一 JUMP_IF_FALSE 使用），比较 iv 与
      整数 Lit；归纳更新唯一：一条 STORE iv update，值由 iv±1 的 BINOP 定义；
      纯 body 无 LABEL/JUMP/RETURN/RAISE/TRY，也不写 iv，且不引用骨架临时量；
      循环前 iv 被整数字面量初始化；trip count 静态可算且 ≤ UNROLL_LIMIT。
    """
    bad = frozenset({"LABEL", "JUMP", "JUMP_IF_FALSE", "RETURN", "RAISE",
                     "RETHROW", "TRY_BEGIN", "TRY_END", "CATCH_BEGIN",
                     "CATCH_END", "TRY_CLOSE"})

    # ---- A. 条件：唯一 JUMP_IF_FALSE + 唯一比较 BINOP ----
    jifs = [k for k in range(li + 1, lj) if body[k].op == "JUMP_IF_FALSE"]
    if len(jifs) != 1:
        return None
    jif = jifs[0]
    jif_args = body[jif].args
    if len(jif_args) != 2:
        return None
    cond, end_label = jif_args
    cb_list = [k for k in range(li + 1, jif)
               if body[k].op == "BINOP" and body[k].args[1] in CMP]
    if len(cb_list) != 1:
        return None
    cb = cb_list[0]
    cbin = body[cb]
    if cbin.args[0] != cond or len(cbin.args) != 4:
        return None
    _, cmpop, cl, cr = cbin.args
    if isinstance(cl, str) and _as_int_lit(cr) is not None:
        raw_iv, limit, iv_on_left = cl, _as_int_lit(cr), True
    elif isinstance(cr, str) and _as_int_lit(cl) is not None:
        raw_iv, limit, iv_on_left = cr, _as_int_lit(cl), False
    else:
        return None
    # 经 LOAD 临时量追溯到真正的归纳变量（用户变量）
    iv = _trace_var(body, li + 1, cb, raw_iv)
    if iv is None or _is_temp(iv):
        return None

    # ---- B. 归纳更新：唯一 STORE iv update + 定义其值的 BINOP ----
    ist = [k for k in range(jif + 1, lj)
           if body[k].op == "STORE" and body[k].args[0] == iv]
    if len(ist) != 1:
        return None
    istore = ist[0]
    sin = body[istore]
    if sin.args[1] != "update":
        return None
    upd_val = sin.args[2]
    ads = [k for k in range(jif + 1, istore)
           if body[k].op == "BINOP" and body[k].args[0] == upd_val]
    if len(ads) != 1:
        return None
    iadd = ads[0]
    ab = body[iadd]
    _, bop, al, ar = ab.args
    if bop == "+":
        if isinstance(al, str) and _as_int_lit(ar) is not None:
            base, step = al, _as_int_lit(ar)
        elif isinstance(ar, str) and _as_int_lit(al) is not None:
            base, step = ar, _as_int_lit(al)
        else:
            return None
    elif bop == "-":
        if isinstance(al, str) and _as_int_lit(ar) is not None:
            base, step = al, -_as_int_lit(ar)
        else:
            return None
    else:
        return None
    if step not in (1, -1):
        return None
    # 归纳 BINOP 的变量操作数也经 LOAD 追溯，必须就是同一个归纳变量
    real_base = _trace_var(body, jif + 1, iadd, base)
    if real_base != iv:
        return None

    # ---- 标记骨架指令 skip（条件段、归纳段及其专用 LOAD）----
    skip = {li, jif, cb, istore, iadd}
    for k in range(li + 1, jif):
        if body[k].op == "LOAD":
            skip.add(k)
    for k in range(jif + 1, iadd):
        ins = body[k]
        if ins.op == "LOAD" and len(ins.args) == 2 \
                and ins.args[0] == base and ins.args[1] == iv:
            skip.add(k)

    # ---- C. 纯 body 干净性，并保证不引用骨架临时量 ----
    # 只收集骨架产生的临时量（用户变量 iv 允许被纯 body 正常读取）
    skip_defs = set()
    for k in skip:
        for d in _defined(body[k]):
            if _is_temp(d):
                skip_defs.add(d)
    pure_idx = []
    for k in range(jif + 1, lj):
        if k in skip:
            continue
        ins = body[k]
        if ins.op in bad:
            return None
        if ins.op == "STORE" and ins.args[0] == iv:
            return None
        if any(s in skip_defs for s in _srcs(ins)):
            return None
        pure_idx.append(k)

    # ---- D. iv 初始值（循环前最近一次 STORE iv Lit）----
    start = None
    for k in range(li - 1, -1, -1):
        ins = body[k]
        if ins.op == "STORE" and len(ins.args) == 3 and ins.args[0] == iv:
            start = _as_int_lit(ins.args[2])
            break
    if start is None:
        return None

    # ---- E. 计算 trip count（先把比较归一化成 iv 在左）----
    norm_cmp = cmpop if iv_on_left else {
        "<": ">", ">": "<", "<=": ">=", ">=": "<=", "==": "==", "!=": "!="
    }.get(cmpop)
    if step == 1:
        if norm_cmp == "<":
            n = limit - start
        elif norm_cmp == "<=":
            n = limit - start + 1
        else:
            return None
    else:
        if norm_cmp == ">":
            n = start - limit
        elif norm_cmp == ">=":
            n = start - limit + 1
        else:
            return None
    if not (1 <= n <= UNROLL_LIMIT):
        return None
    for k in range(n + 1):
        v = start + k * step
        if v < INT64_MIN or v > INT64_MAX:
            return None
    return {"iv": iv, "start": start, "step": step, "n": n,
            "pure_idx": pure_idx, "istore": istore, "end_label": end_label}


def _map_unroll_arg(x, iv, vk, rename):
    if isinstance(x, str):
        if x == iv:
            return _ir.Lit(vk)
        if x in rename:
            return rename[x]
    return x


def _unroll_body(body, st):
    """把规范计数循环完全展开：回边消失，归纳变量引用变常量。

    每次展开都会改变 body 长度，而**外层循环的下标是按展开前的 body 算的**。
    早先的实现一次性取好 loops 从后往前替换，内层展开变长后外层的 lj 就指到了
    body 之外（IndexError: list index out of range）——嵌套循环因此直接编译崩。
    正确做法是每展开一个就重算一次回边，代价是 O(n²)，但展开次数本来就有上限。
    """
    if not _loops(body):
        return body
    while True:
        done = False
        for (li, lj, _name) in sorted(_loops(body), key=lambda t: -t[0]):
            info = _canonical_loop(body, li, lj)
            if info is None:
                continue
            done = True
            break
        if not done:
            return body
        iv, start, step, n = info["iv"], info["start"], info["step"], info["n"]
        iv, start, step, n = info["iv"], info["start"], info["step"], info["n"]
        istore = info["istore"]
        pure = [(orig, body[orig]) for orig in info["pure_idx"]]
        temps = set()
        for _, ins in pure:
            for d in _defined(ins):
                if _is_temp(d):
                    temps.add(d)
        new_parts = []
        for k in range(n):
            vk = start + k * step              # 迭代开始（更新前）的 iv
            vk_after = start + (k + 1) * step  # 归纳更新后的 iv
            rename = {t: "tu%d_%s" % (k, t[1:]) for t in temps}
            for orig, ins in pure:
                # 归纳 STORE 之后的引用读到的是更新后的值
                iv_val = vk_after if orig > istore else vk
                new_args = tuple(_map_unroll_arg(x, iv, iv_val, rename)
                                 for x in ins.args)
                new_parts.append(_ir.Instr(ins.op, new_args, ins.lineno))
        # 循环正常退出后 iv 还要再递增一次，保持循环后读到的值正确
        final_v = start + n * step
        final_store = _ir.Instr("STORE", (iv, "update", _ir.Lit(final_v)),
                                body[lj].lineno)
        body = body[:li] + new_parts + [final_store] + body[lj + 1:]
        st.unroll += 1


def _sig(body):
    return tuple((i.op, i.args) for i in body)


def optimize_body(body, stats=None):
    st = stats or OptStats()
    st.before += len(body)
    # 先在 lower 出来的规整形态上做循环完全展开（此时结构最固定，易安全识别）
    body = _unroll_body(body, st)
    body = _fold_body(body, st)
    # 传播 → 窥孔 → 折叠 → DCE 迭代到不动点（同时收敛展开后的常量体）
    for _ in range(8):
        sig = _sig(body)
        body = _prop_body(body, st)
        body = _peephole_body(body, st)
        body = _fold_body(body, st)
        body = _dead_body(body, st)
        if _sig(body) == sig:
            break
    # 未展开的复杂循环仍在，对它们做不变量外提
    body = _hoist_body(body, st)
    body = _dead_body(body, st)          # 外提后可能又多出可删的
    st.after += len(body)
    return body


def _module_global_names(module):
    """收集模块级变量名（__main__ 内所有 local 作用域 STORE 的目标）。

    这些变量在 main 帧内是局部变量，在其他函数内则是跨帧的模块全局，
    需放入固定的模块全局存储区，而非各函数自己的栈槽。
    """
    names = set()
    for ins in module.main.body:
        if ins.op == "STORE" and len(ins.args) >= 2 and ins.args[1] == "local":
            target = ins.args[0]
            if isinstance(target, str):
                names.add(target)
    return names


def _function_local_names(fn):
    """函数自身的局部绑定名：参数 + 函数内 local/loop 作用域 STORE 目标。

    词法作用域按就近原则解析：这些名字在函数体内绑定的是函数自己的局部，
    即便与某个模块全局同名，在该函数内也不是跨帧全局，SSA 应正常重命名。
    """
    names = set(fn.params)
    for ins in fn.body:
        if ins.op == "STORE" and len(ins.args) >= 2 and ins.args[1] in ("local", "loop"):
            target = ins.args[0]
            if isinstance(target, str):
                names.add(target)
    return names


def optimize_module(module, stats=None):
    """就地优化一个 IRModule 的全部函数（含类方法与字段初始化段）。"""
    st = stats or OptStats()
    targets = [module.main] + list(module.funcs)
    for c in module.classes:
        targets.extend(list(c.methods))
        if c.field_body:
            c.field_body = optimize_body(c.field_body, st)
    for fn in targets:
        fn.body = optimize_body(fn.body, st)
    # SSA 层优化：SCCP（跨块常量+死分支）-> 复制归一 -> CSE（跨块公共子表达式）。
    # 延迟导入：ssa 内部会反向引用 irop，顶层导入会形成循环。
    from . import ssa as _ssa
    # 模块级函数名集合：函数名可作为值传递（如 apply(twice, x)），不是函数内局部
    # 变量，SSA 重命名时需原样保留。
    func_names = {fn.name for fn in targets}
    # 模块级变量：在 __main__ 内是其局部变量（正常 SSA）；在其他函数内是跨帧全局，
    # SSA 重命名时原样保留，不建立函数内版本。
    mod_globals = _module_global_names(module)
    for fn in targets:
        # gate：含 SSA 不支持的指令（异常/切片/断言/OOP 等）或全局赋值的函数跳过
        # SSA，保留上面的线性优化结果，由后端自己的 precheck 拒绝或处理。
        if not _ssa.is_ssa_safe(fn):
            continue
        # 模块全局有跨帧内存语义（native64 落地为 __mod_globals 固定槽），在任何
        # 函数（含 main）内都按非局部名字处理：SSA 不建立函数内版本，CALL 后重新
        # LOAD 即可读到被调用写入的新值；SCCP 对裸名字按 BOTTOM 处理，不会把调用
        # 后的值误当调用前常量而错误折叠（如 ";"+g 被折成 ";"）。
        if fn is module.main:
            nonlocal_names = func_names | mod_globals
        else:
            # 模块全局中与本函数参数/局部同名者，在本函数内绑定局部，需排除。
            own_locals = _function_local_names(fn)
            nonlocal_names = func_names | (mod_globals - own_locals)
        sf = _ssa.function_to_ssa(fn, nonlocal_names)
        _ssa.sccp(sf)
        _ssa.copy_propagate(sf)
        _ssa.cse(sf)
        fn.body = _ssa.ssa_to_body(sf, fn)
        # 清理 SSA 降回后可能残留的冗余 CONST/MOVE（只做折叠+DCE，不重复展开）
        fn.body = _fold_body(fn.body, st)
        fn.body = _dead_body(fn.body, st)
    return st


def summary(module):
    st = OptStats()
    optimize_module(module, st)
    return st
