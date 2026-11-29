# -*- coding: utf-8 -*-
"""Impor SSA（静态单赋值）模块。

在三地址 IR（ir.Instr 线性 body）之上，提供「内存型 LOAD/STORE 形态 <-> SSA 形态」的
双向转换，并作为后续机器无关优化（SCCP / CSE / 强度削弱）的承载层。

每个普通变量在 SSA 里只被赋值一次：
  - 跨控制流汇合的定义，用 Phi 合并；
  - 每个 SSA 值由 (base, version) 唯一标识。

本模块不改语言语义，只改中间表示。整体流程（Cytron 等经典算法）：

  线性 body
    -> CFG（含 pred）
    -> 直接支配 idom / 支配树 / 支配边界 DF
    -> 在 DF 插入 Phi
    -> 沿支配树重命名（版本栈）
    -> [SSA 优化]
    -> out-of-SSA（Phi 降为 MOVE，临界边拆分）
  -> 线性 body（可对接 optc 活跃分析 / 线性扫描 / native64）
"""
from .ir import Lit, Instr
from .optc import KNOWN_GLOBALS
import copy


# ---------------------------------------------------------------------------
# SSA 安全集合：只有后端（optc / native64）真正能编译执行、且 SSA 图能正确表达
# 的指令才进入 SSA。含集合外 op（异常控制流 / 切片 / 断言 / OOP 等）的函数由
# irop 层 gate 跳过 SSA，保留线性优化结果，再由后端自己的 precheck 拒绝或处理。
# ---------------------------------------------------------------------------
SSA_SAFE_OPS = frozenset({
    "LABEL", "CONST", "LOAD", "STORE", "MOVE", "BINOP", "UNOP",
    "JUMP", "JUMP_IF_FALSE", "CALL", "RETURN", "PRINT",
    "LIST", "INDEX", "SETINDEX", "CALLMETHOD", "ITER", "ITER_NEXT",
})


def is_ssa_safe(fn):
    """函数体是否只含 SSA 可处理的指令，且没有 SSA 局部模型不适用的全局/异常结构。"""
    for ins in fn.body:
        if ins.op not in SSA_SAFE_OPS:
            return False
        # global 作用域赋值跨函数帧，SSA 的函数内版本栈无法表达，交给后端拒绝
        if ins.op == "STORE" and ins.args[1] == "global":
            return False
    return True


def _is_local_var(name, nonlocal_names):
    """字符串操作数是否为函数内可 SSA 重命名的局部变量。

    全局布尔/空常量、枚举常量（__enum_*，SSA 之后才内联）、模块级函数名
    （可作为值传递）都不是函数内变量，重命名时原样保留。
    """
    if not isinstance(name, str):
        return False
    if name in KNOWN_GLOBALS:
        return False
    if name.startswith("__enum_"):
        return False
    if nonlocal_names and name in nonlocal_names:
        return False
    return True


# ---------------------------------------------------------------------------
# SSA 数据结构
# ---------------------------------------------------------------------------

class SSAValue:
    """一个 SSA 名字：源变量 base 的第 version 个版本。"""

    __slots__ = ("base", "version")

    def __init__(self, base, version):
        self.base = base
        self.version = version

    def __eq__(self, other):
        return (isinstance(other, SSAValue)
                and other.base == self.base and other.version == self.version)

    def __hash__(self):
        return hash((self.base, self.version))

    def __repr__(self):
        return "%s$%d" % (self.base, self.version)


class Phi:
    """汇合点的 Phi：dst 为 SSAValue，operands 按【前驱块索引】取对应 SSAValue。"""

    __slots__ = ("base", "dst", "operands", "lineno")

    def __init__(self, base, lineno=0):
        self.base = base
        self.dst = None
        self.operands = {}
        self.lineno = lineno


class SSABlock:
    """SSA 基本块：phi 列表 + 普通指令（ir.Instr，操作数为 SSAValue/Lit/标签）。"""

    __slots__ = ("index", "label", "phis", "instructions", "pred", "succ", "lineno")

    def __init__(self, index, label=None):
        self.index = index
        self.label = label
        self.phis = []
        self.instructions = []
        self.pred = []
        self.succ = []
        self.lineno = 0


class SSAFunction:
    __slots__ = ("name", "params", "blocks", "entry_values", "rpo")

    def __init__(self, name):
        self.name = name
        self.params = []
        self.blocks = []
        self.entry_values = {}
        self.rpo = []


# ---------------------------------------------------------------------------
# 指令槽位：哪些 arg 位置是定义(dst)，哪些是变量引用(use)
# 标签 / 函数名 / 操作符 / scope 不参与函数内 SSA 重命名。
# 返回 (dst_pos, use_pos)；dst_pos 为 None 表示无定义。
# ---------------------------------------------------------------------------

def _layout(ins):
    op = ins.op
    a = ins.args
    n = len(a)
    if op == "CONST":
        return 0, []
    if op == "LOAD":
        return 0, [1]
    if op == "MOVE":
        return 0, [1]
    if op == "STORE":
        # 0=name(定义) 1=mode(保留) 2=value(引用)
        return 0, [2]
    if op == "BINOP":
        return 0, [2, 3]
    if op == "UNOP":
        return 0, [2]
    if op == "JUMP":
        return None, []
    if op == "JUMP_IF_FALSE":
        return None, [0]
    if op == "CALL":
        # 0=dst(定义) 1=callee(函数名,保留) 2..=实参(引用)
        return 0, list(range(2, n))
    if op == "RETURN":
        return None, [0]
    if op == "PRINT":
        return None, list(range(n))
    if op == "LIST":
        return 0, list(range(1, n))
    if op == "DICT":
        return 0, list(range(1, n))
    if op == "INDEX":
        return 0, [1, 2]
    if op == "SETINDEX":
        return None, [0, 1, 2]
    if op == "TOSTR":
        return 0, [1]
    if op == "CONCAT":
        return 0, list(range(1, n))
    if op == "CALLMETHOD":
        # 0=dst 1=对象 2=方法名(保留) 3..=实参
        return 0, [1] + list(range(3, n))
    if op == "ITER":
        return 0, [1]
    if op == "ITER_NEXT":
        # 0=元素(定义) 1=迭代器(引用) 2=结束标签(保留)
        return 0, [1]
    raise ValueError("SSA 不支持指令 %s" % op)


# ---------------------------------------------------------------------------
# 阶段 1：从线性 body 构建 CFG（复用 optc 的块划分），补前驱
# ---------------------------------------------------------------------------

def _build_blocks(fn, optc):
    leader_list, bounds, succ, label_block = optc.build_cfg(fn.body)
    blocks = []
    for bi, (start, end) in enumerate(bounds):
        # 块内第一个 LABEL 作为块标签
        label = None
        for idx in range(start, end):
            if fn.body[idx].op == "LABEL":
                label = fn.body[idx].args[0]
                break
        blk = SSABlock(bi, label)
        blk.instructions = [fn.body[idx] for idx in range(start, end)
                            if fn.body[idx].op != "LABEL"]
        blocks.append(blk)
    for bi, ss in succ.items():
        for s in ss:
            blocks[bi].succ.append(s)
            blocks[s].pred.append(bi)
    # build_cfg 不把 ITER_NEXT 当块终结，但运行时它在迭代耗尽时跳到结束标签。
    # 补上这条隐式边，结束块才会在（含 SCCP 的）可达分析里被正确保留，
    # 否则会被当不可达块删除，导致 ITER_NEXT 引用的结束标签 KeyError。
    for blk in blocks:
        for ins in blk.instructions:
            if ins.op == "ITER_NEXT":
                end_bi = label_block[ins.args[2]]
                if end_bi not in blk.succ:
                    blk.succ.append(end_bi)
                if blk.index not in blocks[end_bi].pred:
                    blocks[end_bi].pred.append(blk.index)
    return blocks, bounds, succ


# ---------------------------------------------------------------------------
# 阶段 2：后序 / 逆后序，直接支配 idom（Cooper-Harvey-Kennedy 迭代算法）
# ---------------------------------------------------------------------------

def _postorder(blocks):
    visited = set()
    order = []

    def walk(b):
        if b in visited:
            return
        visited.add(b)
        for s in blocks[b].succ:
            walk(s)
        order.append(b)

    walk(0)
    return order


def _idom(blocks):
    post = _postorder(blocks)
    rpo = list(reversed(post))
    rpo_num = {b: i for i, b in enumerate(rpo)}
    n = len(blocks)
    idom = {b: None for b in range(n)}
    idom[0] = 0

    def intersect(b1, b2):
        f1, f2 = b1, b2
        while f1 != f2:
            while rpo_num[f1] > rpo_num[f2]:
                f1 = idom[f1]
            while rpo_num[f2] > rpo_num[f1]:
                f2 = idom[f2]
        return f1

    changed = True
    while changed:
        changed = False
        for b in rpo:
            if b == 0:
                continue
            preds = [p for p in blocks[b].pred if idom[p] is not None]
            if not preds:
                continue
            new_idom = preds[0]
            for p in preds[1:]:
                new_idom = intersect(p, new_idom)
            if idom[b] != new_idom:
                idom[b] = new_idom
                changed = True
    return idom, rpo


def _reachable(blocks):
    """从入口块（索引 0）沿后继 BFS，返回可达块索引集合。"""
    seen = {0}
    stack = [0]
    while stack:
        b = stack.pop()
        for s in blocks[b].succ:
            if s not in seen:
                seen.add(s)
                stack.append(s)
    return seen


def _dom_children(idom, n):
    children = {b: [] for b in range(n)}
    for b, d in idom.items():
        if d is not None and d != b:
            children[d].append(b)
    return children


# ---------------------------------------------------------------------------
# 阶段 3：支配边界 DF
# ---------------------------------------------------------------------------

def _dom_frontier(blocks, idom):
    n = len(blocks)
    df = {b: set() for b in range(n)}
    for b in range(n):
        if idom[b] is None:
            # 不可达块（无 idom）不参与支配边界
            continue
        # 不要求 pred>=2：当 entry 块本身就是循环头时，函数入口这个隐式前驱不体现
        # 在 pred 里，它只有回边一个显式前驱，但仍是汇合点，必须照常沿 idom 计算，
        # 否则循环头的 Phi 不会被插入，回边后循环变量无法合并。
        for p in blocks[b].pred:
            runner = p
            while runner != idom[b]:
                df[runner].add(b)
                nxt = idom[runner]
                if nxt is None:
                    # 不可达前驱（idom 为 None），支配链到此为止
                    break
                runner = nxt
    return df


# ---------------------------------------------------------------------------
# 阶段 4：收集变量定义块，插入 Phi
# ---------------------------------------------------------------------------

def _def_blocks(blocks, nonlocal_names):
    """base 变量名 -> 出现【普通定义】的块集合（仅函数内局部变量）。"""
    defs = {}
    for blk in blocks:
        for ins in blk.instructions:
            dst, _ = _layout(ins)
            if dst is not None:
                base = ins.args[dst]
                if _is_local_var(base, nonlocal_names):
                    defs.setdefault(base, set()).add(blk.index)
    return defs


def _insert_phis(blocks, df, defs, live_in):
    """剪枝 SSA：只在变量于目标块入口活跃（live-in）时才插 Phi。

    live_in：块索引 -> 该块入口活跃的变量名集合（来自 optc.liveness）。
    不 live-in 的目标块跳过，也不沿该方向继续传播——避免给只在单块内定义使用的
    临时值插出多余 Phi（那会在变量未定义的路径上失配）。
    """
    for base, dblocks in defs.items():
        worklist = list(dblocks)
        has_phi = set()
        seen = set(dblocks)
        while worklist:
            b = worklist.pop()
            for d in sorted(df[b]):
                if d in has_phi:
                    continue
                if base not in live_in[d]:
                    continue
                phi = Phi(base)
                # 放在块最前，记录行号便于诊断
                blocks[d].phis.append(phi)
                has_phi.add(d)
                if d not in seen:
                    seen.add(d)
                    worklist.append(d)


# ---------------------------------------------------------------------------
# 阶段 5：沿支配树重命名
# ---------------------------------------------------------------------------

def _rename(ssafn, blocks, idom, dom_children, fn, nonlocal_names):
    counters = {}
    stacks = {}

    def new_name(base):
        v = counters.get(base, 0)
        counters[base] = v + 1
        val = SSAValue(base, v)
        stacks.setdefault(base, []).append(val)
        return val

    def top(base):
        st = stacks.get(base)
        if not st:
            raise ValueError("变量 %s 在定义前被引用（IR 不合法）" % base)
        return st[-1]

    # 入口：函数参数先建立 version 0
    for p in fn.params:
        ssafn.entry_values[p] = new_name(p)

    def dfs(b):
        blk = blocks[b]
        pushed = []
        # 1) Phi 目标先定义
        for phi in blk.phis:
            if b == 0:
                # entry 块本身是循环头时，函数入口这个隐式前驱没有任何块代为填操作数；
                # 在建立 Phi 新版本前，栈顶正是该变量的入口版本（参数 version 0 或
                # 循环前定义），用保留键 -1 记录为入口操作数，保证 Phi 有两个来源。
                phi.operands[-1] = top(phi.base)
            phi.dst = new_name(phi.base)
            pushed.append(phi.base)
        # 2) 普通指令：先替换引用，再建立定义；非局部名字（全局常量/函数名/枚举）原样保留
        for ins in blk.instructions:
            dst_pos, use_pos = _layout(ins)
            args = list(ins.args)
            for pos in use_pos:
                base = args[pos]
                if _is_local_var(base, nonlocal_names):
                    args[pos] = top(base)
            if dst_pos is not None:
                base = args[dst_pos]
                if _is_local_var(base, nonlocal_names):
                    args[dst_pos] = new_name(base)
                    pushed.append(base)
            ins.args = tuple(args)
        # 3) 为后继块的 Phi 填来自本块的操作数
        for s in blk.succ:
            for phi in blocks[s].phis:
                phi.operands[b] = top(phi.base)
        # 4) 递归支配树子块
        for ch in dom_children[b]:
            dfs(ch)
        # 5) 弹出本块定义，恢复栈
        for base in pushed:
            stacks[base].pop()

    dfs(0)


# ---------------------------------------------------------------------------
# 入口：把一个 IRFunction 转成 SSAFunction
# ---------------------------------------------------------------------------

def function_to_ssa(fn, nonlocal_names=None):
    from . import optc
    nonlocal_names = nonlocal_names or set()
    ssafn = SSAFunction(fn.name)
    ssafn.params = list(fn.params)
    blocks, bounds, succ0 = _build_blocks(fn, optc)
    # 剪枝 SSA 需要的块级活跃信息（块索引与 SSABlock 一致）
    live_in, _ = optc.liveness(fn.body, bounds, succ0)
    idom, rpo = _idom(blocks)
    ssafn.rpo = rpo
    dom_children = _dom_children(idom, len(blocks))
    df = _dom_frontier(blocks, idom)
    defs = _def_blocks(blocks, nonlocal_names)
    _insert_phis(blocks, df, defs, live_in)
    _rename(ssafn, blocks, idom, dom_children, fn, nonlocal_names)
    # 剔除入口不可达块（如 break/return 之后残留的不可达跳转），并清理可达块
    # 对它们的边引用；这是语义保持的死块消除，也让后续分析工作在干净 CFG 上。
    reachable = _reachable(blocks)
    for blk in blocks:
        if blk.index in reachable:
            blk.pred = [p for p in blk.pred if p in reachable]
            blk.succ = [s for s in blk.succ if s in reachable]
    ssafn.blocks = [b for b in blocks if b.index in reachable]
    return ssafn


# ---------------------------------------------------------------------------
# 文本渲染（调试 / 测试快照）
# ---------------------------------------------------------------------------

def _operand_text(x):
    if isinstance(x, SSAValue):
        return repr(x)
    if isinstance(x, Lit):
        return repr(x.value)
    return str(x)


def render_ssa(ssafn):
    out = ["; SSA function %s" % ssafn.name]
    for blk in ssafn.blocks:
        head = blk.label if blk.label else ("bb%d" % blk.index)
        out.append("%s:        ; pred=%s" % (head, blk.pred))
        for phi in blk.phis:
            pairs = ", ".join("%d:%s" % (p, repr(v))
                              for p, v in sorted(phi.operands.items()))
            out.append("    phi %s <- {%s}" % (repr(phi.dst), pairs))
        for ins in blk.instructions:
            tail = ", ".join(_operand_text(a) for a in ins.args)
            out.append("    %-10s %s" % (ins.op, tail))
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# out-of-SSA：临界边拆分 + Phi 降为 MOVE + 重新生成线性 body
# ---------------------------------------------------------------------------

def _split_critical_edges(blocks):
    """克隆块（pred/succ 改为对象引用），对含 Phi 块的临界入边做拆分。

    返回 (clones, redirect)：
      clones   线性顺序的最终块列表（含新建拆分块）；
      redirect {(原前驱整数索引, 块整数索引) -> 最终直接前驱块对象}。
    """
    # 入参 blocks 已剔除不可达块，但其 pred/succ 仍记录【原始整数索引】；
    # 需建立原始索引 -> 克隆块的映射再解析，不能直接用索引下标 clones。
    # 克隆块保留原始索引（index 不要求连续，线性化只依赖列表顺序），
    # 这样 redirect 的键与 Phi.operands 里记录的原始前驱索引一致。
    clones = [SSABlock(blk.index, blk.label) for blk in blocks]
    clone_by_orig = {blk.index: clones[i] for i, blk in enumerate(blocks)}
    clone_by_obj = {blk: clones[i] for i, blk in enumerate(blocks)}

    def _ref(x):
        # 兼容整数索引（真实 SSA）与对象引用（手工构造）两种 pred/succ 表示
        if isinstance(x, SSABlock):
            return clone_by_obj[x]
        return clone_by_orig[x]

    for i, blk in enumerate(blocks):
        clones[i].phis = list(blk.phis)
        # 深拷贝指令，后续修改终结指令不会污染原 SSA
        clones[i].instructions = [copy.deepcopy(x) for x in blk.instructions]
        clones[i].lineno = blk.lineno
    for i, blk in enumerate(blocks):
        clones[i].succ = [_ref(s) for s in blk.succ]
        clones[i].pred = [_ref(p) for p in blk.pred]

    redirect = {}
    result = list(clones)
    seq = 0
    for b in clones:
        for p in list(b.pred):
            redirect[(p.index, b.index)] = p
        if not b.phis:
            continue
        for p in list(b.pred):
            if len(p.succ) <= 1:
                continue
            # p 是条件块（终结 JUMP_IF_FALSE），边 p->b 为临界边，需拆分。
            # p.succ 顺序约定：[0]=条件假的跳转目标，[1]=条件真的 fallthrough。
            seq += 1
            m = SSABlock(-1, "L_split_%d" % seq)
            m.pred = [p]
            m.succ = [b]
            m.instructions = [Instr("JUMP", (b.label,), b.lineno)]
            term = p.instructions[-1]
            if term.op == "JUMP":
                # 无条件跳转（如 for 循环回边）：唯一目标直接改指向拆分块。
                # JUMP 只有一个 label 参数，不能套用 JUMP_IF_FALSE 的 (cond,label) 写法，
                # 否则会拼出带两个参数的非法 JUMP。
                term.args = (m.label,)
            elif b is p.succ[0]:
                # JUMP_IF_FALSE：b 是条件假跳转目标，保留 cond（args[0]），改 label
                term.args = (term.args[0], m.label)
            else:
                # JUMP_IF_FALSE 的 fallthrough 边：在条件分支后补显式 JUMP 到拆分块，
                # 否则物理 fallthrough 会落到错误的下一块。
                p.instructions.append(
                    Instr("JUMP", (m.label,), term.lineno))
            p.succ = [m if x is b else x for x in p.succ]
            b.pred = [m if x is p else x for x in b.pred]
            redirect[(p.index, b.index)] = m
            result.append(m)
    return result, redirect


def _collect_values(ssafn, blocks):
    """收集全部 SSAValue，返回去重列表（保持出现顺序）。"""
    seen = set()
    vals = []

    def note(v):
        if isinstance(v, SSAValue) and v not in seen:
            seen.add(v)
            vals.append(v)

    for blk in blocks:
        for phi in blk.phis:
            note(phi.dst)
            for v in phi.operands.values():
                note(v)
        for ins in blk.instructions:
            for x in ins.args:
                note(x)
    return vals


def _build_name_map(ssafn, fn, blocks):
    """SSAValue -> 合法且唯一的字符串名。

    函数参数映射回原参数名；其余值优先沿用原 base 名（单版本变量因此保持原名，
    下游类型推断/调试仍能按原名定位），仅当原名已被占用（多版本/同名冲突）时
    才退化为 base_vN 唯一命名。
    """
    name_map = {}
    taken = set(fn.params)
    for p in fn.params:
        sv = ssafn.entry_values[p]
        name_map[sv] = p
        taken.add(p)

    def fresh(base):
        if base not in taken:
            taken.add(base)
            return base
        k = 0
        cand = "%s_v%d" % (base, k)
        while cand in taken:
            k += 1
            cand = "%s_v%d" % (base, k)
        taken.add(cand)
        return cand

    for v in _collect_values(ssafn, blocks):
        if v not in name_map:
            name_map[v] = fresh(v.base)
    return name_map


def _lower_operand(x, name_map):
    if isinstance(x, SSAValue):
        return name_map[x]
    return x


def _convert_instruction(ins, name_map):
    """深拷贝一条指令，把其中 SSAValue 操作数替换为字符串名。

    被 SSA 重命名的局部变量（STORE 的 name 是 SSAValue）：其「更新」已拆成不同
    版本 + Phi MOVE，每个版本都是独立的新值定义，mode 降为 local；若保留 update，
    Evaluator/后端会把新版本当成未声明变量。
    nonlocal 名字（STORE 的 name 是原始字符串，SSA 未重命名、原样保留）：其跨帧
    内存语义没有改变，必须保留原始 mode（update/global），否则后端会把模块全局
    变量误当成函数内局部变量，破坏寻址。
    """
    store_name = ins.args[0] if ins.op == "STORE" else None
    new_args = list(_lower_operand(x, name_map) for x in ins.args)
    if ins.op == "STORE" and isinstance(store_name, SSAValue):
        new_args[1] = "local"
    return Instr(ins.op, tuple(new_args), ins.lineno,
                 synthetic=getattr(ins, "synthetic", False))


def ssa_to_body(ssafn, fn):
    """把 SSAFunction 降回可对接现有后端的线性 Instr 列表（语义保持）。"""
    final_blocks, redirect = _split_critical_edges(ssafn.blocks)
    name_map = _build_name_map(ssafn, fn, ssafn.blocks)

    # 为每个 Phi 在其（拆分后的）直接前驱块准备 MOVE
    # moves_for: 块对象 -> 待插入的 MOVE 指令列表
    # entry_moves: entry 循环头 Phi 的函数入口操作数（保留键 -1），统一放在循环头
    # LABEL 之前（循环外，只执行一次）。
    moves_for = {id(b): [] for b in final_blocks}
    entry_moves = []
    for b in final_blocks:
        for phi in b.phis:
            dst_name = name_map[phi.dst]
            for orig_p_idx, val in phi.operands.items():
                src_name = _lower_operand(val, name_map)
                move = Instr("MOVE", (dst_name, src_name), phi.lineno)
                if orig_p_idx == -1:
                    entry_moves.append(move)
                else:
                    pred_block = redirect[(orig_p_idx, b.index)]
                    moves_for[id(pred_block)].append(move)

    out = []
    # 入口 Phi 操作数 MOVE 放在函数最开头、循环头 LABEL 之前：只在函数进入时执行
    # 一次。回边 JUMP 指向循环头 LABEL，不会回到这里；若放进循环头块，每次回边都会
    # 把循环变量重置为参数初始值，造成死循环。
    out.extend(entry_moves)
    for order, b in enumerate(final_blocks):
        # 块标签：只要块带 label 就输出。entry 块通常无 label，但当函数第一个语句
        # 就是循环（while/for）时，entry 块会携带循环条件标签，且该标签被循环回边
        # 的 JUMP 引用——此时不能因 order==0 而跳过，否则回边找不到标签。
        if b.label:
            out.append(Instr("LABEL", (b.label,), b.lineno))

        converted = [_convert_instruction(i, name_map)
                     for i in b.instructions]
        block_moves = moves_for[id(b)]

        # MOVE 需在块的无条件终止 JUMP 之前；其余情况追加到末尾。
        if converted and converted[-1].op == "JUMP":
            converted = converted[:-1] + block_moves + [converted[-1]]
        else:
            converted = converted + block_moves
        out.extend(converted)
    return out


# ---------------------------------------------------------------------------
# SSA 优化：SCCP 稀疏条件常量传播（Wegman-Zadeck）
# ---------------------------------------------------------------------------

_S_TOP = object()
_S_BOTTOM = object()


def _meet(old, new):
    if old is _S_TOP:
        return new
    if old is _S_BOTTOM:
        return _S_BOTTOM
    if new is _S_TOP:
        return old
    if new is _S_BOTTOM:
        return _S_BOTTOM
    if type(old) is not type(new):
        return _S_BOTTOM
    if old == new:
        return old
    return _S_BOTTOM


def _is_const_lattice(c):
    return c is not _S_TOP and c is not _S_BOTTOM


def _compact_indices(blocks):
    """把块索引压缩为连续的 0..n-1，同步更新 pred/succ 与 Phi.operands 键。

    SCCP 删除不可达块后会留下不连续的原始索引，而本模块的遍历算法（_postorder/
    _idom/_dom_frontier 等）假设索引连续且等于列表下标，故删块后必须重编号。
    """
    old_to_new = {b.index: k for k, b in enumerate(blocks)}
    # 先统一改 index，再改边，边映射基于固定的 old_to_new
    for b in blocks:
        b.index = old_to_new[b.index]
    for b in blocks:
        b.pred = [old_to_new[p] for p in b.pred]
        b.succ = [old_to_new[s] for s in b.succ]
        for phi in b.phis:
            # 键 -1 是函数入口操作数，不是块索引，重编号时保持 -1
            phi.operands = {(-1 if p == -1 else old_to_new[p]): v
                            for p, v in phi.operands.items()}


def sccp(ssafn):
    """在 SSA 上做稀疏条件常量传播，原地改写并返回统计 dict。

    同时完成：常量传播、可折叠条件分支的死边裁剪、不可达块删除。
    """
    from .irop import _fold, _NONE
    blocks = ssafn.blocks
    by_idx = {b.index: b for b in blocks}
    pos = {b.index: k for k, b in enumerate(blocks)}
    label_block = {}
    for b in blocks:
        if b.label:
            label_block[b.label] = b.index

    cell = {}
    uses = {}

    def get(v):
        if isinstance(v, Lit):
            return v.value
        if isinstance(v, SSAValue):
            return cell.get(v, _S_TOP)
        # 裸名字（模块全局/函数名等 nonlocal，无函数内 SSA 版本）：其值在运行时
        # 由其他帧决定，本函数内未知，保守按 BOTTOM 处理。若误返回 TOP，依赖它的
        # JUMP_IF_FALSE 会一直等待永不到来的 cell 更新而不加任何边，后继块被整段
        # 当作不可达删除，产生悬空标签。
        return _S_BOTTOM

    # 建立 SSAValue -> 依赖它的 (块, 指令/Phi) 映射
    for b in blocks:
        for phi in b.phis:
            for v in phi.operands.values():
                if isinstance(v, SSAValue):
                    uses.setdefault(v, []).append((b.index, ("phi", phi)))
        for ins in b.instructions:
            _, upos = _layout(ins)
            for pst in upos:
                v = ins.args[pst]
                if isinstance(v, SSAValue):
                    uses.setdefault(v, []).append((b.index, ins))

    ssa_wl = []

    # 函数参数来自调用者，函数内未知，初始化为 BOTTOM；否则依赖参数的表达式会停在
    # TOP，使其后继块被误判为不可达而删除。
    for pname in ssafn.params:
        cell[ssafn.entry_values[pname]] = _S_BOTTOM

    def set_cell(v, val):
        old = cell.get(v, _S_TOP)
        merged = _meet(old, val)
        if merged != old:
            cell[v] = merged
            for bi, thing in uses.get(v, []):
                ssa_wl.append((bi, thing))
            return True
        return False

    def visit_phi(phi, b):
        res = _S_TOP
        # entry 循环头：函数入口边（保留键 -1）在 entry 块可达时生效
        if b.index == 0 and -1 in phi.operands:
            res = _meet(res, get(phi.operands[-1]))
        for p_idx in b.pred:
            if (p_idx, b.index) in exec_edges:
                res = _meet(res, get(phi.operands[p_idx]))
        set_cell(phi.dst, res)

    def fallthrough_idx(b):
        k = pos[b.index]
        if k + 1 < len(blocks):
            return blocks[k + 1].index
        return None

    def add_block_successors(b):
        """根据块的终结指令添加可执行后继；空块（仅 LABEL）也能正确 fallthrough。

        这是控制流边的唯一权威入口，保证没有指令的空块仍能把边接到下一块。
        """
        # ITER_NEXT 在迭代耗尽时隐式跳到结束标签，无论块末终结指令是什么
        # （for 循环块末通常是回边 JUMP），都要补上这条边，否则结束块在 SCCP
        # 可达性里没有入边，被当不可达块删除而导致结束标签 KeyError。
        for x in b.instructions:
            if x.op == "ITER_NEXT":
                add_edge(b.index, label_block[x.args[2]])
        term = b.instructions[-1] if b.instructions else None
        if term is not None and term.op == "JUMP":
            add_edge(b.index, label_block[term.args[0]])
            return
        if term is not None and term.op == "JUMP_IF_FALSE":
            c = get(term.args[0])
            tgt, fall = label_block[term.args[1]], fallthrough_idx(b)
            if c is _S_TOP:
                # 条件未定：暂不加边，待条件 cell 更新后由 uses 重新触发
                return
            if c is _S_BOTTOM:
                add_edge(b.index, tgt)
                if fall is not None:
                    add_edge(b.index, fall)
            elif c:
                if fall is not None:
                    add_edge(b.index, fall)
            else:
                add_edge(b.index, tgt)
            return
        if term is None or term.op != "RETURN":
            fall = fallthrough_idx(b)
            if fall is not None:
                add_edge(b.index, fall)

    def visit_ins(b, ins):
        op, a = ins.op, ins.args
        if op == "CONST":
            set_cell(a[0], a[1].value)
        elif op == "MOVE":
            set_cell(a[0], get(a[1]))
        elif op == "LOAD":
            # SSA 下读变量即取其唯一版本，等价 MOVE
            set_cell(a[0], get(a[1]))
        elif op == "STORE":
            # SSA 下写变量（a[0]=该版本, a[2]=值）等价 MOVE，mode 已无内存语义
            set_cell(a[0], get(a[2]))
        elif op == "BINOP":
            x, y = get(a[2]), get(a[3])
            if x is _S_BOTTOM or y is _S_BOTTOM:
                set_cell(a[0], _S_BOTTOM)
            elif x is _S_TOP or y is _S_TOP:
                pass
            else:
                r = _fold(a[1], x, y)
                set_cell(a[0], _S_BOTTOM if r is _NONE else r)
        elif op == "UNOP":
            x = get(a[2])
            if x is _S_BOTTOM:
                set_cell(a[0], _S_BOTTOM)
            elif x is _S_TOP:
                pass
            elif a[1] == "-" and isinstance(x, (int, float)) \
                    and not isinstance(x, bool):
                set_cell(a[0], -x)
            elif a[1] == "not":
                set_cell(a[0], not x)
            elif a[1] == "+" and isinstance(x, (int, float)):
                set_cell(a[0], x)
            else:
                set_cell(a[0], _S_BOTTOM)
        elif op in ("CALL", "LIST", "DICT", "INDEX", "TOSTR",
                    "CONCAT", "CALLMETHOD", "ITER", "ITER_NEXT"):
            set_cell(a[0], _S_BOTTOM)

        # 控制流边统一由 add_block_successors 处理（空块也能正确 fallthrough）；
        # 这里仅当终结的 JUMP_IF_FALSE 因条件 cell 变化被重新触发时再评估一次，
        # add_edge 幂等，重复添加无害。
        is_term = bool(b.instructions) and b.instructions[-1] is ins
        if is_term and op == "JUMP_IF_FALSE":
            add_block_successors(b)

    exec_edges = set()
    exec_blocks = set()
    cfg_wl = []

    def add_edge(p_idx, s_idx):
        if (p_idx, s_idx) not in exec_edges:
            cfg_wl.append((p_idx, s_idx))

    entry = blocks[0]
    exec_blocks.add(entry.index)
    # entry 块本身是循环头时，它的 Phi 不会再走“新块加入”分支，必须在初始化时
    # 显式 visit；否则这些 Phi 停在 TOP，依赖它们的循环条件也停在 TOP，JIF 因
    # TOP 不加边，循环体被误判为不可达而整段删除。
    for phi in entry.phis:
        visit_phi(phi, entry)
    # 入口指令入队，并显式处理入口后继（空块/普通块 fallthrough 也能接边）。
    for ins in entry.instructions:
        ssa_wl.append((entry.index, ins))
    add_block_successors(entry)

    while cfg_wl or ssa_wl:
        while cfg_wl:
            p_idx, s_idx = cfg_wl.pop()
            if (p_idx, s_idx) in exec_edges:
                continue
            exec_edges.add((p_idx, s_idx))
            sb = by_idx[s_idx]
            if s_idx not in exec_blocks:
                exec_blocks.add(s_idx)
                for phi in sb.phis:
                    visit_phi(phi, sb)
                for ins in sb.instructions:
                    ssa_wl.append((s_idx, ins))
                # 显式处理后继，空块也能正确接边
                add_block_successors(sb)
            else:
                for phi in sb.phis:
                    visit_phi(phi, sb)
        while ssa_wl:
            b_idx, thing = ssa_wl.pop()
            if isinstance(thing, tuple) and thing and thing[0] == "phi":
                visit_phi(thing[1], by_idx[b_idx])
            else:
                visit_ins(by_idx[b_idx], thing)

    # ---- 改写：常量替换 + 分支折叠 + 不可达块删除 ----
    stats = {"constants": 0, "branches": 0, "blocks_removed": 0}
    new_blocks = []
    for b in blocks:
        if b.index not in exec_blocks:
            stats["blocks_removed"] += 1
            continue
        # Phi：常量则删除并在块首插 CONST
        kept_phis = []
        const_heads = []
        for phi in b.phis:
            c = get(phi.dst)
            if _is_const_lattice(c):
                const_heads.append(Instr("CONST", (phi.dst, Lit(c)), phi.lineno))
                stats["constants"] += 1
            else:
                kept_phis.append(phi)
        b.phis = kept_phis

        new_ins = list(const_heads)
        for ins in b.instructions:
            dst_pos, _ = _layout(ins)
            if dst_pos is not None:
                dst = ins.args[dst_pos]
                # STORE 是用户变量的定义/绑定，即使值为常量也保留 STORE 形态；
                # 若降为 CONST，下游 DCE 会把变量声明当未使用临时值删除，破坏绑定
                # （及类型推断对原变量名的依赖）。
                if (ins.op != "STORE" and isinstance(dst, SSAValue)
                        and _is_const_lattice(get(dst))):
                    new_ins.append(Instr("CONST", (dst, Lit(get(dst))), ins.lineno))
                    stats["constants"] += 1
                    continue
            if ins.op == "JUMP_IF_FALSE":
                c = get(ins.args[0])
                if _is_const_lattice(c):
                    stats["branches"] += 1
                    if c:
                        continue  # 条件恒真：删除分支，直接 fallthrough
                    new_ins.append(Instr("JUMP", (ins.args[1],), ins.lineno))
                    continue
            new_ins.append(ins)
        b.instructions = new_ins
        new_blocks.append(b)

    # 清理可达块对已删块的边引用
    live_idx = {b.index for b in new_blocks}
    for b in new_blocks:
        b.pred = [p for p in b.pred if p in live_idx]
        b.succ = [s for s in b.succ if s in live_idx]
        # 同步剔除 Phi 对已删前驱的操作数，否则 _compact_indices 重映射时
        # 会在 old_to_new 里找不到已删块索引而 KeyError。保留键 -1（函数入口
        # 操作数），它不是块索引，不能被 live_idx 过滤。
        for phi in b.phis:
            phi.operands = {p: v for p, v in phi.operands.items()
                            if p == -1 or p in live_idx}
    ssafn.blocks = new_blocks
    _compact_indices(new_blocks)
    return stats


# ---------------------------------------------------------------------------
# SSA 优化：复制传播（LOAD/MOVE 归一），为 CSE 等做准备
# ---------------------------------------------------------------------------

def copy_propagate(ssafn):
    """把 LOAD/MOVE 的 dst 在所有引用处替换为源，并删除已无引用的复制指令。

    SSA 下 LOAD t, v 与 MOVE t, v 都是纯复制；多次 LOAD 同一版本会产生不同临时
    名，归一后下游表达式（如乘法）才能呈现相同签名供 CSE 识别。返回删除条数。
    """
    blocks = ssafn.blocks
    repl = {}

    def resolve(v):
        cur, guard = v, set()
        while isinstance(cur, SSAValue) and cur in repl and cur not in guard:
            guard.add(cur)
            cur = repl[cur]
        return cur

    for b in blocks:
        for ins in b.instructions:
            if ins.op in ("LOAD", "MOVE") and isinstance(ins.args[1], SSAValue):
                repl[ins.args[0]] = ins.args[1]

    def canon(x):
        return resolve(x) if isinstance(x, SSAValue) else x

    for b in blocks:
        for phi in b.phis:
            phi.operands = {p: canon(v) for p, v in phi.operands.items()}
        for ins in b.instructions:
            _, upos = _layout(ins)
            args = list(ins.args)
            for pst in upos:
                args[pst] = canon(args[pst])
            ins.args = tuple(args)

    used = set()
    for b in blocks:
        for phi in b.phis:
            for v in phi.operands.values():
                if isinstance(v, SSAValue):
                    used.add(v)
        for ins in b.instructions:
            _, upos = _layout(ins)
            for pst in upos:
                if isinstance(ins.args[pst], SSAValue):
                    used.add(ins.args[pst])

    removed = 0
    for b in blocks:
        kept = []
        for ins in b.instructions:
            if ins.op in ("LOAD", "MOVE") and ins.args[0] not in used:
                removed += 1
                continue
            kept.append(ins)
        b.instructions = kept
    return removed


# ---------------------------------------------------------------------------
# SSA 优化：CSE 公共子表达式消除（基于支配树）
# ---------------------------------------------------------------------------

def cse(ssafn):
    """沿支配树消除冗余的纯算术表达式（BINOP/UNOP），原地改写并返回统计。

    SSA 下每个值唯一定义，相同 op 且操作数（SSAValue/Lit）完全相同的表达式
    必然产生相同值；若该表达式在支配当前块的路径上已出现，则当前副本冗余，
    降为 MOVE 取已有值，保留 dst 以兼容现有引用。
    """
    blocks = ssafn.blocks
    idom, _ = _idom(blocks)
    dom_children = _dom_children(idom, len(blocks))
    available = {}
    stats = {"eliminated": 0}

    def signature(ins):
        # 裸字符串名字是模块全局/非局部变量（native64 落地为 __mod_globals 固定槽），
        # 不满足 SSA「每个值唯一定义」：它会被 STORE(update) 或被调用函数改写。
        # 含这种操作数的表达式不能跨块当公共子表达式，否则会在循环回边复用陈旧值。
        if ins.op == "BINOP":
            if isinstance(ins.args[2], str) or isinstance(ins.args[3], str):
                return None
            return ("BINOP", ins.args[1], ins.args[2], ins.args[3])
        if ins.op == "UNOP":
            if isinstance(ins.args[2], str):
                return None
            return ("UNOP", ins.args[1], ins.args[2])
        return None

    def dfs(b_idx):
        blk = blocks[b_idx]
        added = []
        new_ins = []
        for ins in blk.instructions:
            sig = signature(ins)
            if sig is not None and sig in available:
                # 冗余表达式：dst 改为取支配路径上的已有值
                new_ins.append(Instr("MOVE", (ins.args[0], available[sig]),
                                     ins.lineno))
                stats["eliminated"] += 1
            else:
                if sig is not None:
                    available[sig] = ins.args[0]
                    added.append(sig)
                new_ins.append(ins)
        blk.instructions = new_ins
        for ch in dom_children[b_idx]:
            dfs(ch)
        for sig in added:
            del available[sig]

    dfs(blocks[0].index)
    return stats
