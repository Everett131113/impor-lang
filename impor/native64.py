# -*- coding: utf-8 -*-
"""Impor 原生 x64 后端（真 AOT，零外部工具链）。

在三地址 IR（TAC）之上，自己做：
  1. 标量类型推断（让机器码知道 print 操作数是 int/bool/str/none）；
  2. 复用 optc 的 CFG / 活跃分析 / 线性扫描寄存器分配内核；
  3. 把 TAC 直接发射成 x86-64 机器码（含整数转字符串等运行时例程）；
  4. 由 pe64 链接成可在 Windows 直接运行的 PE（.exe）。

不调用任何汇编器/链接器/编译器。能力边界与 optc 一致（标量过程式核心），
本版 print 支持 int/bool/str/none；print 浮点（需 dtoa）编译期干净拒绝。
"""
import os
import struct

from . import optc
from .x64asm import Asm, REG
from .pe64 import link_exe, TEXT_RVA
from .dtoa_rt import DtoaRt, RDATA_STRINGS
from .atod_rt import AtodRt
from .builtin_rt import (BuiltinRt, BUILTIN_RDATA, M_DIV_ZERO,
                         M_OVF_ADD, M_OVF_SUB, M_OVF_MUL)
from .heap_rt import (HeapRt, HEAP_RDATA, G_SYM, G_SIZE, G_LINE,
                      ITER_LIST, ITER_IDX, LIST_LEN, LIST_ELEMS,
                      G_LOS, G_LOS_COUNT, G_LOS_SLOTS, G_TOTAL,
                      MEM_COMMIT_RESERVE, PAGE_READWRITE, MEM_RELEASE,
                      TAG_STR, L1, L2, L3, L4, L5, L6)
from .interpreter import ImporException, parse_source, strip_header
from .ir import IRError, Lit, Instr, IRFunction

# 原生后端可映射的内建函数
NATIVE_BUILTINS = frozenset(
    {"len", "int", "str", "ord", "chr", "div", "range", "cstr_to_str",
     # 5.10.0：自举工具链系统内建（文件/进程/参数）
     "exit", "args", "to_num", "to_str", "strcut", "exedir", "fileexists",
     "filemv", "fileread", "filewrite", "filewritebytes", "system", "str_eq",
     # 5.18.0（系统语言 S1）：内存模型内建
     "sizeof", "offsetof", "alloc",
    # 5.19.0（S4）：Linux 系统调用直通（裸机档的主要 I/O 手段）
    "os_read", "os_write", "os_open", "os_close",
    "os_stat", "os_stat_size", "os_stat_mode", "os_lseek", "os_mmap_file",
    "os_mmap_shared", "os_munmap", "os_argc", "os_argv", "os_strlen",
    # 5.20.0（S5 加载器）：按子程序自己的 p_vaddr/p_flags 铺段、收回权限、跨映像跳转
    "os_map_at", "os_mprotect", "os_jump",
    # 5.21.0（S6）：特权指令。CPL>0 执行一律 #GP，所以它们本身就是 ring0 的自证
    "outb", "inb", "cpu_cs", "cpu_cr3", "tlb_flush", "ctx_switch",
    "lidt", "cpu_cr2", "isr_addr", "sti",
    # 5.33.0（S7）：CR0.WP。置上之后"ring0 写只读页"同样 #PF，W^X 才对整个系统成立
    "cpu_cr0", "cpu_wp_on",
    "lgdt", "ltr", "enter_user",
    "syscall_enable",
     "peek8", "peek16", "peek32", "peek64",
     "poke8", "poke16", "poke32", "poke64",
     "memzero", "memcpy",
     # 5.18.0（系统语言 S2）：按元素步长定位，替代手算 i * stride
     "elem"})

# 5.18.0：按宽度的裸内存访问（宽度 -> 字节数）
_PEEK_WIDTHS = {"peek8": 1, "peek16": 2, "peek32": 4, "peek64": 8}


def _as_int_literal(x):
    """IR 操作数是整数常量时返回其值，否则 None（用于必须编译期知道的参数）。"""
    if isinstance(x, Lit) and isinstance(x.value, int) \
            and not isinstance(x.value, bool):
        return x.value
    return None
_POKE_WIDTHS = {"poke8": 1, "poke16": 2, "poke32": 4, "poke64": 8}


def _describe_operand(x):
    """把 IR 操作数说人话，供"类型未知，没法比较"这类诊断点名。"""
    if isinstance(x, Lit):
        v = x.value
        if isinstance(v, bool):
            return "真/假常量"
        if isinstance(v, int):
            return "常量 %d" % v
        if isinstance(v, float):
            return "常量 %r" % v
        if isinstance(v, str):
            return "字符串常量"
        return "空常量"
    return "`%s`" % (x,)

# 5.19.0（S4）：Linux 系统调用直通。号写死在这里而不是引 linux_rt，
# 是为了内建分派表保持纯数据、不在模块导入期牵连平台模块。
# x86-64: read=0 write=1 open=2 close=3 mmap=9 munmap=11 exit_group=231
_OS_CALLS = {"os_read": 0, "os_write": 1, "os_open": 2, "os_close": 3,
             "os_stat": 4, "os_lseek": 8, "os_munmap": 11}
_OS_ARITY = {"os_open": 3, "os_read": 3, "os_write": 3, "os_close": 1,
             "os_stat": 2, "os_lseek": 3, "os_munmap": 2}
# 进程启动参数：_start 把栈顶的 argc/argv 抄进这两个槽（argc, argv 基址）
OS_ARGS_SYM = "__os_args"
# struct stat（x86-64）：只承诺这两个字段
_STAT_SIZE_OFF = 48
_STAT_MODE_OFF = 24
# 内建名 -> (宽度, 偏移)
_STAT_FIELDS = {"os_stat_size": (8, _STAT_SIZE_OFF),
                "os_stat_mode": (4, _STAT_MODE_OFF)}

# 5.18.0：标量类型的字节宽度。这是 sizeof() 的唯一口径来源。
_TYPE_BYTES = {
    "u8": 1, "i8": 1, "bool": 1, "byte": 1,
    "u16": 2, "i16": 2, "short": 2,
    "u32": 4, "i32": 4, "f32": 4, "float": 4,
    "u64": 8, "i64": 8, "int": 8, "f64": 8, "double": 8,
    "usize": 8, "isize": 8, "ptr": 8, "str": 8, "char": 8,
    "list": 8, "dict": 8, "none": 8,
}


def _const_str(op):
    """把 IR 操作数当编译期字符串取出来（只认字面量）。"""
    v = getattr(op, "value", None)
    return v if isinstance(v, str) else None

# 诊断导出（infer_types 内部描述，仅供调试脚本读取）
_INFER_DBG = {}
# 原生后端在标量之外额外支持的容器/堆指令（运行时见 heap_rt）
NATIVE_CONTAINER_OPS = frozenset({
    "LIST", "DICT", "INDEX", "SETINDEX", "CALLMETHOD", "ITER", "ITER_NEXT"})
NATIVE_SUPPORTED_OPS = optc.SUPPORTED_OPS | NATIVE_CONTAINER_OPS
# 每个内建字符串结果缓冲的固定字节数
STRBUF_SIZE = 32
# 5.8.0：常量 ffi_call 的参数量如需暂存区（8 个 8 字节槽）与单个宽字符缓冲字节数
# （260 个 UTF-16 码元，够覆盖 Win32 常用路径/文本上限）
FFI_TMP_SIZE = 64
FFI_WBUF_SIZE = 520
# 宽字符返回值转 UTF-8 的缓冲：260 个码元最多 780 字节，留到 1024
FFI_RET_BUF = 1024
# 宽字符转换调用要用的两个栈参数（[rsp+32]/[rsp+40]）与暂存区之间的间隙
FFI_GAP = 16

# 模块级全局变量存储区（可写 .data，独立于 GC 的 __gc_globals）
MOD_G_SYM = "__mod_globals"

# 5.10.0 系统内建（文件/进程/目录）：需要栈上的宽字符工作区
SYS_WIDE_BUILTINS = frozenset(
    {"fileexists", "filemv", "fileread", "filewrite", "filewritebytes",
     "exedir", "args"})
SYS_TMP_BYTES = 64          # 通用暂存（8 个 8 字节槽）
SYS_WBUF_BYTES = FFI_WBUF_SIZE  # 单个宽字符缓冲（与 FFI 同宽，520）


def _sys_wbuf_count(callee):
    """单个系统内建调用点需要的宽字符缓冲个数（每个可容纳 260 个 UTF-16 码元）。"""
    if callee == "filemv":
        return 2
    if callee == "exedir":
        # 第一个存 UTF-16 模块路径，第二个存转回的 UTF-8 目录
        return 2
    return 1


# system 内建：CreateProcessW 走 cmd.exe，命令行宽前缀（不含 NUL，运行时拼接用户命令）
# 用 /S 并在用户命令外整体包一对引号：/S 让 cmd 只剥这层外层引号、保留命令内部引号，
# 避免含引号命令（"path\cc64.bat" out.c -o "out.exe"）被 cmd 误剥首尾引号。
SYS_CMD_PREFIX = "__sys_cmd_prefix"
SYS_RDATA = {
    SYS_CMD_PREFIX: "cmd.exe /S /c ".encode("utf-16-le"),
}

# 常量解析的「解析不出」哨兵（5.8.0 ffi_call 烘焙用）
_FFI_UNKNOWN = object()

# optc 的 R0..R5（线性扫描编号）-> 真实 x64 保留寄存器编号
# 全部选非易失寄存器，函数 prologue 统一保存，跨调用天然安全。
REAL_REGS = [REG["rbx"], REG["r12"], REG["r13"],
             REG["r14"], REG["r15"], REG["rdi"]]
# 临时/scratch 寄存器（非保留，调用约定易失）
T_RAX, T_RCX, T_RDX, T_R8, T_R9, T_R10, T_R11 = (
    REG["rax"], REG["rcx"], REG["rdx"], REG["r8"],
    REG["r9"], REG["r10"], REG["r11"])

# 6 个保留寄存器在 prologue 的 push 顺序（与 REAL_REGS 对应）
PUSH_REGS = list(REAL_REGS)
PUSH_BYTES = 8 * len(PUSH_REGS)          # 48

# SSE2 scratch XMM（调用约定易失，浮点运算临时用）
XMM0, XMM1 = 0, 1
XMM5 = 5  # 调用约定中不承载参数的易失 xmm，用作浮点栈参数临时

# 类型字符串
T_INT, T_FLOAT, T_BOOL, T_STR, T_NONE, T_UNKNOWN, T_LIST, T_DICT = (
    "int", "float", "bool", "str", "none", "unknown", "list", "dict")

_CMP_OPS = frozenset({"==", "!=", "<", ">", "<=", ">="})


def _lit_type(v):
    if isinstance(v, bool):
        return T_BOOL
    if isinstance(v, int):
        return T_INT
    if isinstance(v, float):
        return T_FLOAT
    if isinstance(v, str):
        return T_STR
    if v is None:
        return T_NONE
    return T_UNKNOWN


def _merge(a, b):
    if a == b:
        return a
    if a == T_UNKNOWN:
        return b
    if b == T_UNKNOWN:
        return a
    if {a, b} == {T_INT, T_FLOAT}:
        return T_FLOAT
    return T_UNKNOWN


def _bin_type(op, tx, ty):
    if op in _CMP_OPS:
        return T_BOOL
    if op == "+" and tx == T_STR and ty == T_STR:
        return T_STR
    if op == "/":
        return T_FLOAT
    if op in ("//", "%"):
        if tx == T_INT and ty == T_INT:
            return T_INT
        if tx == T_UNKNOWN or ty == T_UNKNOWN:
            return T_UNKNOWN
        return T_FLOAT
    if op in ("+", "-", "*"):
        if tx == T_STR or ty == T_STR:
            return T_UNKNOWN
        if tx == T_INT and ty == T_INT:
            return T_INT
        if tx == T_UNKNOWN or ty == T_UNKNOWN:
            return T_UNKNOWN
        return T_FLOAT
    if op in ("&", "|", "^", "<<", ">>"):
        return T_INT
    return T_UNKNOWN


# 5.35.0：返回整数、类型里写死的内建。
# 这里少一个名字，后果不是"少一点优化"——`peek64(addr)` 会被当成 unknown，
# 于是 `if a == b`（两侧都是未知）在原生档走 __rt_eq_dyn 动态分派（多一次调用），
# 在裸机档干脆链接失败（没有运行时，__rt_eq_dyn 根本不存在）。
# 所以这张表是"语义"，不是"优化"：列进去的每一个，返回值都确实是 rax 里的整数。
_INT_RET_BUILTINS = frozenset({
    # 按宽度裸读，返回读出来的整数
    "peek8", "peek16", "peek32", "peek64",
    # 端口/控制寄存器/中断栈地址/系统调用入口地址
    "inb", "cpu_cs", "cpu_cr0", "cpu_cr2", "cpu_cr3", "cpu_wp_on",
    "isr_addr", "syscall_enable",
    # 编译期折叠成整数的地址运算
    "sizeof", "offsetof",
    # Linux 系统调用直通：返回值就是 rax（-errno 也是整数）
    "os_read", "os_write", "os_open", "os_close", "os_stat", "os_stat_size",
    "os_stat_mode", "os_lseek", "os_mmap_file", "os_mmap_shared", "os_munmap",
    "os_argc", "os_argv", "os_strlen", "os_map_at", "os_mprotect",
    # 任务切换返回 rax
    "ctx_switch",
})


def _builtin_ret_type(name):
    # len/int/ord/div 返回整数；str/chr/cstr_to_str 返回字符串；range 返回列表
    if name in _INT_RET_BUILTINS:
        return T_INT
    if name in ("len", "int", "ord", "div", "system", "to_num"):
        return T_INT
    if name in ("str", "chr", "cstr_to_str", "exedir", "fileread", "to_str",
                "strcut"):
        return T_STR
    if name == "range":
        return T_LIST
    if name in ("fileexists",):
        return T_BOOL
    if name in ("filemv", "filewrite", "filewritebytes"):
        return T_BOOL
    if name == "args":
        return T_LIST
    # to_num 运行期可能返回 int 或 float，由专用发射逻辑处理；exit 不返回
    return T_UNKNOWN


def inline_enum_constants(module):
    """把无载荷枚举成员（编译期整型常量）的引用内联为字面量。

    枚举在 parser 里脱糖为 __main__ 的全局 `__enum_类型_成员 = Num`，
    但 native64 没有跨函数的全局变量槽（变量按函数局部栈/寄存器分配），
    独立函数无法访问 __main__ 帧里的枚举值。枚举值本就是编译期常量，
    故从 main 提取常量映射，把所有【使用位置】上的枚举名替换为 Lit。
    """
    consts = {}
    for ins in module.main.body:
        if (ins.op == "STORE" and ins.args[0].startswith("__enum_")
                and ins.args[1] == "global"
                and isinstance(ins.args[2], Lit)):
            consts[ins.args[0]] = ins.args[2].value
    if not consts:
        return

    def rewrite(ins):
        dst, _ = optc._analyze(ins)
        newargs = []
        changed = False
        for x in ins.args:
            if isinstance(x, str) and x in consts and x != dst:
                newargs.append(Lit(consts[x]))
                changed = True
            else:
                newargs.append(x)
        return Instr(ins.op, newargs, ins.lineno) if changed else ins

    for fn in [module.main] + list(module.funcs):
        fn.body = [rewrite(ins) for ins in fn.body]


# 单态化：类型 -> 函数名后缀
_SPEC_SUFFIX = {
    T_INT: "i", T_FLOAT: "f", T_STR: "s", T_BOOL: "b",
    T_LIST: "l", T_DICT: "d", T_NONE: "n", T_UNKNOWN: "u"}


def _spec_name(base, sig):
    suf = "".join(_SPEC_SUFFIX.get(t, "u") for t in sig)
    return "%s__%s" % (base, suf)


def _site_arg_type(x, env):
    if isinstance(x, Lit):
        return _lit_type(x.value)
    if isinstance(x, str):
        if x in optc.KNOWN_GLOBALS:
            return _lit_type(optc.KNOWN_GLOBALS[x])
        return env.get(x, T_UNKNOWN)
    return T_UNKNOWN


def monomorphize(module):
    """按调用点实参类型为每个用户函数生成特化副本（泛型擦除的静态化）。

    一份共享的泛型函数会被不同类型调用，参数/返回无法用单一静态类型统一，
    调用方与被调方对参数落在 GPR 还是 XMM 的判断会不一致。这里迭代到不动点：
    每轮先 infer_types 拿到当前各调用点实参的准确类型，为新出现的
    (函数, 实参类型签名) 克隆特化函数，并把调用点 callee 指向特化名；
    特化函数内部的调用在下一轮 infer 后继续展开，直到没有新特化。
    最后删除不再被任何调用点引用的原始（未特化）函数。
    """
    originals = {fn.name for fn in [module.main] + list(module.funcs)}
    spec_map = {}        # (base, sig) -> 特化函数名

    for _ in range(12):
        envs, _ = infer_types(module)
        current = [module.main] + list(module.funcs)
        name_set = {fn.name for fn in current}
        base_by_name = {fn.name: fn for fn in current}

        call_sites = []    # (fn, idx, callee, sig)
        new_specs = []
        for fn in current:
            env = envs[fn.name]
            for idx, ins in enumerate(fn.body):
                if ins.op != "CALL" or ins.args[1] in NATIVE_BUILTINS:
                    continue
                callee = ins.args[1]
                sig = tuple(_site_arg_type(x, env) for x in ins.args[2:])
                call_sites.append((fn, idx, callee, sig))
                if (callee in originals and callee in name_set
                        and (callee, sig) not in spec_map):
                    sname = _spec_name(callee, sig)
                    spec_map[(callee, sig)] = sname
                    new_specs.append((callee, sig, sname))

        for base, sig, sname in new_specs:
            src = base_by_name[base]
            clone = IRFunction(
                sname, src.params,
                [Instr(i.op, i.args, i.lineno,
                       synthetic=getattr(i, "synthetic", False))
                 for i in src.body],
                src.lineno, is_main=False, is_method=src.is_method)
            module.funcs.append(clone)

        for fn, idx, callee, sig in call_sites:
            target = spec_map.get((callee, sig))
            if target is None:
                continue
            ins = fn.body[idx]
            fn.body[idx] = Instr(
                ins.op, (ins.args[0], target) + ins.args[2:], ins.lineno,
                synthetic=getattr(ins, "synthetic", False))

        if not new_specs:
            break

    # 删除不再被任何调用点引用的原始函数（保留 main）
    referenced = set()
    for fn in [module.main] + list(module.funcs):
        for ins in fn.body:
            if ins.op == "CALL":
                referenced.add(ins.args[1])
    module.funcs = [
        fn for fn in module.funcs
        if fn.name in referenced or fn.name not in originals]


# ============================================================
# 类型推断：每个函数建立 变量名 -> 类型，迭代到不动点（含跨函数调用）
# ============================================================
def _scan_ffi_ret(module):
    """5.8.0：从常量形式的 ffi_call 里读出声明的返回类型，供类型推断使用。

    类型推断原本不认识 ffi_call，会把结果当成 T_UNKNOWN，进而让 print 走错分支。
    """
    hints = {}
    for fn in [module.main] + list(module.funcs):
        for ins in fn.body:
            a = ins.args
            if ins.op != "CALL" or len(a) < 2 or a[1] != "ffi_call":
                continue
            if not isinstance(a[0], str):
                continue
            rt = "int"
            if len(a) > 5 and isinstance(a[5], Lit):
                rt = str(a[5].value).strip().lower()
            hints[id(ins)] = T_STR if rt in ("str", "cstr", "char*") else T_INT
    return hints


def infer_types(module, ffi_ret=None):
    order = [module.main] + list(module.funcs)
    envs = {fn.name: {p: T_UNKNOWN for p in fn.params} for fn in order}
    ret = {fn.name: T_UNKNOWN for fn in order}
    names = {fn.name for fn in order}
    fn_by_name = {fn.name: fn for fn in order}
    # 模块级全局变量名（与 NativeEmitter.mod_global_names 同口径）：
    # 函数内引用这些名字时，类型须从 main 帧推断结果取，否则会被当成 unknown，
    # 导致 str+str 拼接结果误判为 unknown、代码生成错误走整数加法。
    mod_global_names = set()
    for _ins in module.main.body:
        if (_ins.op == "STORE" and len(_ins.args) >= 2 and _ins.args[1] == "local"
                and isinstance(_ins.args[0], str)):
            mod_global_names.add(_ins.args[0])
    # 每个函数自身的局部名集合（参数 + 函数内 STORE local 目标），用于遮蔽
    # 同名模块全局：函数内局部变量即使与全局同名，类型也须从本函数 env 取，
    # 而不是被强制取 main 帧（否则局部 list 类型丢失，返回类型退化为 unknown）。
    local_names = {}
    for _fn in order:
        if _fn.is_main:
            local_names[_fn.name] = set()
            continue
        _names = set(_fn.params)
        for _ins in _fn.body:
            if (_ins.op == "STORE" and len(_ins.args) >= 2
                    and _ins.args[1] == "local"
                    and isinstance(_ins.args[0], str)):
                _names.add(_ins.args[0])
        local_names[_fn.name] = _names
    cur_local = [set()]
    # lower 会在每个函数末尾无条件补一条合成的 RETURN None（不可达兜底），
    # 记录其下标，推断返回类型时跳过，避免污染真实返回类型。
    synth_ret = set()
    for fn in order:
        body = fn.body
        # 5.10.0：优先用 lower 打的 synthetic 标记识别不可达兜底 RETURN，
        # 不再依赖「必须是最后一条」——SSA 重排后兜底 RETURN 可能落在函数中间
        # （后面跟循环回边），旧的位置检测会漏判，导致 str+none 误并为 unknown。
        for idx, ins in enumerate(body):
            if ins.op == "RETURN" and getattr(ins, "synthetic", False):
                synth_ret.add((fn.name, idx))
        if body:
            last = body[-1]
            if last.op == "RETURN" and not isinstance(last.args[0], str) \
                    and last.args[0].value is None:
                synth_ret.add((fn.name, len(body) - 1))

    def operand_type(x, env):
        if isinstance(x, str):
            if x in optc.KNOWN_GLOBALS:
                return _lit_type(optc.KNOWN_GLOBALS[x])
            if x in mod_global_names and x not in cur_local[0]:
                # 模块全局变量：类型在 main 帧推断，跨函数引用时从 main env 取
                return envs[module.main.name].get(x, T_UNKNOWN)
            return env.get(x, T_UNKNOWN)
        return _lit_type(x.value)

    # list 变量 -> (元素类型, 内层元素类型)，支持嵌套 list 的类型传播
    list_desc = {}

    # 函数返回 list 时，其返回值的 (元素类型, 内层类型) 描述，
    # 供调用点把返回 list 的元素类型传播给接收变量（否则索引结果恒为 unknown）。
    ret_desc = {fn.name: (T_UNKNOWN, T_UNKNOWN) for fn in order}

    def _dkey(fnname, name):
        # 模块全局 list 跨函数共享同一描述（在多处 append/读取）；
        # 局部 SSA 临时名（t1/t2/...）按函数隔离，避免跨函数同名污染。
        if name in mod_global_names:
            return ("__G__", name)
        return (fnname, name)

    def merge_desc(fnname, name, et, inner):
        key = _dkey(fnname, name)
        oet, oin = list_desc.get(key, (T_UNKNOWN, T_UNKNOWN))
        net, nin = _merge(oet, et), _merge(oin, inner)
        if (net, nin) != (oet, oin):
            list_desc[key] = (net, nin)
            return True
        return False

    def get_desc(fnname, name):
        return list_desc.get(_dkey(fnname, name), (T_UNKNOWN, T_UNKNOWN))

    def has_desc(fnname, name):
        return _dkey(fnname, name) in list_desc

    # ---- dict 值类型传播：按静态 key 字符串跟踪每个 dict 身份的值类型 ----
    dict_id_of = {}           # 变量 dkey -> dict 身份 token
    dict_val = {}             # token -> {keystr: valtype}
    dict_list_desc = {}      # token -> {keystr: (元素类型, 内层类型)}
    list_elem_did = {}        # list dkey -> 元素 dict token
    ret_did = {}              # 函数名 -> 返回 dict token
    ret_list_elem_did = {}    # 函数名 -> 返回 list 的元素 dict token
    _did_n = [0]

    def _static_str(x):
        if isinstance(x, Lit) and isinstance(x.value, str):
            return x.value
        return None

    def _did_get(fnname, name, create=False):
        key = _dkey(fnname, name)
        if key in dict_id_of:
            return dict_id_of[key]
        if not create:
            return None
        tok = _did_n[0]
        _did_n[0] += 1
        dict_id_of[key] = tok
        dict_val[tok] = {}
        return tok

    def _did_set_name(fnname, name, tok):
        # 把 dict 身份 tok 绑定到变量；若变量已有另一身份，合并两者的值表
        key = _dkey(fnname, name)
        old = dict_id_of.get(key)
        if old is None:
            dict_id_of[key] = tok
            dict_val.setdefault(tok, {})
            return True
        if old == tok:
            return False
        tm = dict_val.get(tok, {})
        for kk, vv in tm.items():
            ov = dict_val[old].get(kk, T_UNKNOWN)
            nv = _merge(ov, vv)
            if nv != ov:
                dict_val[old][kk] = nv
        return True

    def _merge_dval(tok, keystr, vt):
        m = dict_val.setdefault(tok, {})
        ov = m.get(keystr, T_UNKNOWN)
        nv = _merge(ov, vt)
        if nv != ov:
            m[keystr] = nv
            return True
        return False

    def _set_dlist(tok, keystr, et, inner):
        # 记录 dict 中某个 list 值的元素描述，单调合并
        m = dict_list_desc.setdefault(tok, {})
        oet, oin = m.get(keystr, (T_UNKNOWN, T_UNKNOWN))
        net, nin = _merge(oet, et), _merge(oin, inner)
        if (net, nin) != (oet, oin):
            m[keystr] = (net, nin)
            return True
        return False

    def _get_dlist(tok, keystr):
        return dict_list_desc.get(tok, {}).get(
            keystr, (T_UNKNOWN, T_UNKNOWN))

    def _get_dval(fnname, name, keystr):
        if keystr is None:
            return T_UNKNOWN
        tok = _did_get(fnname, name)
        if tok is None:
            return T_UNKNOWN
        return dict_val.get(tok, {}).get(keystr, T_UNKNOWN)

    for _ in range(40):
        changed = False
        for fn in order:
            cur_local[0] = local_names[fn.name]
            env = envs[fn.name]
            for idx, ins in enumerate(fn.body):
                op, a = ins.op, ins.args
                new = None
                if op == "CONST":
                    new = (a[0], _lit_type(a[1].value))
                elif op in ("LOAD", "MOVE"):
                    new = (a[0], operand_type(a[1], env))
                    srcname = a[1]
                    if isinstance(srcname, str) and has_desc(fn.name, srcname):
                        if merge_desc(fn.name, a[0],
                                      *get_desc(fn.name, srcname)):
                            changed = True
                    src_tok = _did_get(fn.name, srcname)
                    if src_tok is not None:
                        if _did_set_name(fn.name, a[0], src_tok):
                            changed = True
                    sle = list_elem_did.get(_dkey(fn.name, srcname))
                    if sle is not None:
                        if list_elem_did.get(_dkey(fn.name, a[0])) != sle:
                            list_elem_did[_dkey(fn.name, a[0])] = sle
                            changed = True
                elif op == "STORE":
                    new = (a[0], operand_type(a[2], env))
                    valname = a[2]
                    if isinstance(valname, str) and has_desc(fn.name, valname):
                        if merge_desc(fn.name, a[0],
                                      *get_desc(fn.name, valname)):
                            changed = True
                    sv_tok = _did_get(fn.name, valname)
                    if sv_tok is not None:
                        if _did_set_name(fn.name, a[0], sv_tok):
                            changed = True
                    svle = list_elem_did.get(_dkey(fn.name, valname))
                    if svle is not None:
                        if list_elem_did.get(_dkey(fn.name, a[0])) != svle:
                            list_elem_did[_dkey(fn.name, a[0])] = svle
                            changed = True
                elif op == "BINOP":
                    new = (a[0], _bin_type(
                        a[1], operand_type(a[2], env),
                        operand_type(a[3], env)))
                elif op == "UNOP":
                    t = operand_type(a[2], env)
                    if a[1] == "not":
                        t = T_BOOL
                    new = (a[0], t)
                elif op == "CALL":
                    callee = a[1]
                    if ffi_ret and id(ins) in ffi_ret:
                        new = (a[0], ffi_ret[id(ins)])
                    elif callee in NATIVE_BUILTINS:
                        new = (a[0], _builtin_ret_type(callee))
                        if callee == "range":
                            # range 返回整数列表，登记其元素类型为 int
                            if merge_desc(fn.name, a[0], T_INT, T_UNKNOWN):
                                changed = True
                        elif callee == "args":
                            # 命令行参数列表，元素均为字符串
                            if merge_desc(fn.name, a[0], T_STR, T_UNKNOWN):
                                changed = True
                    else:
                        new = (a[0], ret.get(callee, T_UNKNOWN))
                        # 用户函数返回 list：把其返回元素描述传播给接收变量
                        if callee in ret_desc:
                            if merge_desc(fn.name, a[0],
                                          *ret_desc[callee]):
                                changed = True
                        # 用户函数返回 dict / 元素为 dict 的 list：传播身份
                        if callee in ret_did:
                            if _did_set_name(fn.name, a[0], ret_did[callee]):
                                changed = True
                        if callee in ret_list_elem_did:
                            old = list_elem_did.get(_dkey(fn.name, a[0]))
                            nlt = ret_list_elem_did[callee]
                            if old != nlt:
                                list_elem_did[_dkey(fn.name, a[0])] = nlt
                                changed = True
                    # 调用点实参类型 -> 被调用函数参数（前向传播，迭代到不动点）
                    if callee in envs:
                        cparams = fn_by_name[callee].params
                        cenv = envs[callee]
                        for j, argx in enumerate(a[2:]):
                            if j >= len(cparams):
                                break
                            argty = operand_type(argx, env)
                            pname = cparams[j]
                            oldp = cenv.get(pname, T_UNKNOWN)
                            mtp = _merge(oldp, argty)
                            if mtp != oldp:
                                cenv[pname] = mtp
                                changed = True
                            # list 实参的元素描述（list_desc）一并传播给形参，
                            # 否则函数内 list 形参的元素类型恒为 unknown。
                            # 实参描述在调用方作用域，形参落在被调方作用域。
                            if (argty == T_LIST and isinstance(argx, str)
                                    and has_desc(fn.name, argx)):
                                if merge_desc(callee, pname,
                                              *get_desc(fn.name, argx)):
                                    changed = True
                            # dict 实参身份 / 元素为 dict 的 list 实参传播给形参
                            if isinstance(argx, str):
                                atok = _did_get(fn.name, argx)
                                if atok is not None:
                                    if _did_set_name(callee, pname, atok):
                                        changed = True
                                ale = list_elem_did.get(_dkey(fn.name, argx))
                                if ale is not None:
                                    pk = _dkey(callee, pname)
                                    if list_elem_did.get(pk) != ale:
                                        list_elem_did[pk] = ale
                                        changed = True
                elif op == "LIST":
                    new = (a[0], T_LIST)
                    et = T_UNKNOWN
                    inner = T_UNKNOWN
                    for it in a[1:]:
                        et = _merge(et, operand_type(it, env))
                        if isinstance(it, str) and has_desc(fn.name, it):
                            inner = _merge(inner, get_desc(fn.name, it)[0])
                    if merge_desc(fn.name, a[0], et, inner):
                        changed = True
                elif op == "DICT":
                    new = (a[0], T_DICT)
                    dtok = _did_get(fn.name, a[0], create=True)
                    dflat = a[1:]
                    for dj in range(len(dflat) // 2):
                        dk = _static_str(dflat[2 * dj])
                        dv = dflat[2 * dj + 1]
                        if dk is not None:
                            dvt = operand_type(dv, env)
                            if _merge_dval(dtok, dk, dvt):
                                changed = True
                            # 值是 list 变量：记录其元素描述，供取出时传播
                            if dvt == T_LIST and isinstance(dv, str) \
                                    and has_desc(fn.name, dv):
                                if _set_dlist(dtok, dk,
                                              *get_desc(fn.name, dv)):
                                    changed = True
                elif op == "SETINDEX":
                    container, sidx, sval = a[0], a[1], a[2]
                    sk = _static_str(sidx)
                    stok = _did_get(fn.name, container)
                    if sk is not None and stok is not None:
                        svt = operand_type(sval, env)
                        if _merge_dval(stok, sk, svt):
                            changed = True
                        if svt == T_LIST and isinstance(sval, str) \
                                and has_desc(fn.name, sval):
                            if _set_dlist(stok, sk,
                                          *get_desc(fn.name, sval)):
                                changed = True
                elif op == "INDEX":
                    base = a[1]
                    bty = operand_type(base, env)
                    if bty == T_STR:
                        # 字符串下标返回单字符字符串
                        new = (a[0], T_STR)
                    elif bty == T_DICT:
                        # 按静态 key 查该 dict 已记录的值类型
                        dkey_str = _static_str(a[2])
                        dvtype = _get_dval(fn.name, base, dkey_str)
                        new = (a[0], dvtype)
                        # 取出的值是 list：把记录的元素描述传播给接收变量
                        if dvtype == T_LIST:
                            dtok2 = _did_get(fn.name, base)
                            if dtok2 is not None and dkey_str is not None:
                                dlet, dnin = _get_dlist(dtok2, dkey_str)
                                if merge_desc(fn.name, a[0], dlet, dnin):
                                    changed = True
                    else:
                        if isinstance(base, str):
                            et, inner = get_desc(fn.name, base)
                        else:
                            et, inner = T_UNKNOWN, T_UNKNOWN
                        new = (a[0], et)
                        if et == T_LIST:
                            # 取出的元素本身是 list，其元素类型 = 内层类型
                            if merge_desc(fn.name, a[0],
                                          inner, T_UNKNOWN):
                                changed = True
                        if et == T_DICT and isinstance(base, str):
                            # list 元素是 dict：继承元素 dict 身份
                            ltok = list_elem_did.get(_dkey(fn.name, base))
                            if ltok is not None:
                                if _did_set_name(fn.name, a[0], ltok):
                                    changed = True
                elif op == "CALLMETHOD":
                    obj, mname = a[1], a[2].value
                    if mname == "append":
                        new = (a[0], T_NONE)
                        et = operand_type(a[3], env) if len(a) > 3 \
                            else T_UNKNOWN
                        nin = T_UNKNOWN
                        # 嵌套 list：append 一个 list 时，把它的元素类型作为内层描述，
                        # 否则 rows->f2->字符串 这类两层 list 的内层类型会丢失。
                        if (et == T_LIST and len(a) > 3
                                and isinstance(a[3], str)
                                and has_desc(fn.name, a[3])):
                            nin = get_desc(fn.name, a[3])[0]
                        if merge_desc(fn.name, obj, et, nin):
                            changed = True
                        # append 一个 dict：记录 list 元素 dict 身份
                        if et == T_DICT and len(a) > 3:
                            src_tok = _did_get(fn.name, a[3])
                            if src_tok is not None:
                                old = list_elem_did.get(_dkey(fn.name, obj))
                                if old != src_tok:
                                    list_elem_did[_dkey(fn.name, obj)] = src_tok
                                    changed = True
                elif op == "ITER":
                    # 迭代器变量继承源 list 的元素描述
                    src = a[1]
                    if isinstance(src, str) and has_desc(fn.name, src):
                        if merge_desc(fn.name, a[0],
                                      *get_desc(fn.name, src)):
                            changed = True
                elif op == "ITER_NEXT":
                    # 取出的元素类型 = 迭代器（即源 list）的元素类型
                    itv = a[1]
                    et = get_desc(fn.name, itv)[0] if (
                        isinstance(itv, str) and has_desc(fn.name, itv)) \
                        else T_UNKNOWN
                    new = (a[0], et)
                if new is not None:
                    nm, ty = new
                    old = env.get(nm, T_UNKNOWN)
                    mt = _merge(old, ty)
                    if mt != old:
                        env[nm] = mt
                        changed = True
                if op == "RETURN" and (fn.name, idx) not in synth_ret:
                    ty = operand_type(a[0], env)
                    mt = _merge(ret[fn.name], ty)
                    if mt != ret[fn.name]:
                        ret[fn.name] = mt
                        changed = True
                    # 返回 list 变量：把其元素描述累积到函数级 ret_desc
                    if (isinstance(a[0], str) and ty == T_LIST
                            and has_desc(fn.name, a[0])):
                        et0, in0 = ret_desc[fn.name]
                        let0, lin0 = get_desc(fn.name, a[0])
                        net0, nin0 = _merge(et0, let0), _merge(in0, lin0)
                        if (net0, nin0) != (et0, in0):
                            ret_desc[fn.name] = (net0, nin0)
                            changed = True
                    # 返回 dict / 元素为 dict 的 list：记录身份供调用点继承
                    rt_tok = _did_get(fn.name, a[0])
                    if ty == T_DICT and rt_tok is not None:
                        if ret_did.get(fn.name) != rt_tok:
                            ret_did[fn.name] = rt_tok
                            changed = True
                    if ty == T_LIST:
                        le_tok = list_elem_did.get(_dkey(fn.name, a[0]))
                        if le_tok is not None and \
                                ret_list_elem_did.get(fn.name) != le_tok:
                            ret_list_elem_did[fn.name] = le_tok
                            changed = True
        if not changed:
            break

    global _INFER_DBG
    _INFER_DBG = {
        "ret_desc": ret_desc, "list_desc": list_desc,
        "dict_id_of": dict_id_of, "dict_val": dict_val,
        "dict_list_desc": dict_list_desc,
        "list_elem_did": list_elem_did, "ret_did": ret_did,
        "ret_list_elem_did": ret_list_elem_did}
    return envs, ret


# ============================================================
# 字符串池：去重收集 rdata 字符串（统一加 \0，供 strlen 与 WriteFile 使用）
# ============================================================
class StringPool:
    def __init__(self):
        self._bytes = {}
        self.data = {}
        self.n = 0

    def get(self, s):
        b = s.encode("utf-8") + b"\0"
        if b in self._bytes:
            return self._bytes[b]
        sym = "__str%d" % self.n
        self.n += 1
        self._bytes[b] = sym
        # 5.10.0 末尾附加 8 字节码点缓存槽（初始 0），供 strcut 惰性建表，
        # 与 gc_alloc 动态字符串的槽布局保持一致。
        self.data[sym] = b + b"\0" * 8
        return sym


class FloatPool:
    """浮点常量池：按 64 位 bits 去重，rdata 存 8 字节原始 double。"""

    def __init__(self):
        self._bits = {}
        self.data = {}
        self.n = 0

    def get(self, v):
        bits = struct.unpack("<Q", struct.pack("<d", v))[0]
        if bits in self._bits:
            return self._bits[bits]
        sym = "__flt%d" % self.n
        self.n += 1
        self._bits[bits] = sym
        self.data[sym] = struct.pack("<Q", bits)
        return sym


# 比较运算符 -> setcc 条件助记符（整数 CMP：有符号条件码）
_CMP_CC = {"==": "je", "!=": "jne", "<": "jl",
           ">": "jg", "<=": "jle", ">=": "jge"}
# 浮点 comisd：结果由 CF/ZF 表达，用无符号条件码
_FP_CMP_CC = {"==": "je", "!=": "jne", "<": "jb",
              ">": "ja", "<=": "jbe", ">=": "jae"}


def _align16(v):
    return (v + 15) & ~15


def _spill_disp(k):
    # rbp 之下先有 6 个保留寄存器（48 字节），再排 spill 槽
    return -(PUSH_BYTES + 8 * (k + 1))


class NativeEmitter:
    def __init__(self, module, target="win", freestanding=False, base=None,
                 kernel=False):
        self.freestanding = freestanding
        # 5.21.0（S6）：内核档。隐含裸机档，且入口是 32 位 Multiboot 引导前缀。
        self.kernel = kernel
        self._k64_patch = -1
        # 映像基址（仅 ELF 目标有意义）：None = 用 elf64 的默认 0x400000。
        # 5.20.0 的加载器要把它给自己挪开，才能空出子程序的固定地址。
        self.base = base
        self.module = module
        self.target = target
        self.asm = Asm()
        self.pool = StringPool()
        self.fpool = FloatPool()
        inline_enum_constants(module)
        monomorphize(module)
        self.envs, self.ret = infer_types(module, _scan_ffi_ret(module))
        self.order = [module.main] + list(module.funcs)
        self.fnset = {fn.name for fn in self.order}
        # 每个函数编译期分配结果
        self.info = {}
        # 每个函数帧底的调用区大小（shadow32 + 栈参数，16 对齐）
        self.call_area = {}
        # 内建字符串结果缓冲：(函数名, 指令下标) -> 缓冲编号；每函数计数
        self.strbuf_map = {}
        self.strbuf_count = {}
        self._bool_n = 0
        self._b_n = 0
        self.rbp = REG["rbp"]
        # 5.8.0：常量 ffi_call 烘焙（编译期确定 DLL/函数/参数，发 Win64 调用）
        self.ffi_desc = {}      # id(Instr) -> 描述字典
        self.ffi_skip = set()   # 被烘焙吃掉的 LIST/CONST 指令 id（不再发射）
        self.ffi_imports = {}   # dll(小写) -> [函数名, ...]（保序去重）
        self.ffi_str_count = {}  # 函数名 -> 该函数需要的宽字符缓冲个数
        # 5.10.0：ffi 返回 str/cstr（且已改调 W 版）时的 UTF-8 回写缓冲
        self.ffi_ret_map = {}    # (函数名, 指令下标) -> 缓冲编号
        self.ffi_ret_count = {}
        # 5.10.0：系统内建调用点 -> 宽字符缓冲起始索引；每函数宽字符缓冲总数
        self.sys_wbuf_map = {}
        self.sys_wbuf_count = {}
        # 模块级全局变量：统一放 __mod_globals 区，每个变量一个 8 字节槽（int/ptr/str/float 同宽）
        self.mod_global_names = set()
        for _ins in module.main.body:
            if (_ins.op == "STORE" and len(_ins.args) >= 2 and _ins.args[1] == "local"
                    and isinstance(_ins.args[0], str)):
                self.mod_global_names.add(_ins.args[0])
        self.global_slot = {name: k for k, name in enumerate(sorted(self.mod_global_names))}
        # 模块全局变量的类型：取 main 帧推断结果，供所有函数查询
        main_env = self.envs[module.main.name]
        self.global_type = {name: main_env.get(name, T_UNKNOWN)
                           for name in self.mod_global_names}

    # ---------- 对外 ----------
    def build(self):
        self._collect_ffi()
        self._precheck()
        self._alloc_all()
        if self.kernel:
            self._emit_kernel_boot()
        self._emit_runtime()
        for fn in self.order:
            self._emit_function(fn)
        self._emit_start()
        if self.kernel:
            self._patch_kernel_boot()
        # 字符串池前后加边界符号，供 __rt_hash 识别 find_block=0 的静态字符串
        # 字面量（整数/指针与静态串都无 GC 块，需靠区间区分，保证静态串走 FNV
        # 内容哈希，与 GC 堆字符串哈希一致，dict 开放寻址才能正确命中）。
        rdata = {"__rstr_begin": b"\0"}
        rdata.update(self.pool.data)
        rdata["__rstr_end"] = b"\0"
        rdata.update(self.fpool.data)
        if not self.freestanding:
            rdata.update(RDATA_STRINGS)
            rdata.update(BUILTIN_RDATA)
            rdata.update(HEAP_RDATA)
            rdata.update(SYS_RDATA)
        mod_size = _align16(max(16, 8 * len(self.global_slot)))
        if self.freestanding:
            # 只留程序真正会写到的槽。332 KB 的调试缓冲是"诊断能力"，
            # 裸机档第一刀就是把它整块摘掉——这也是 S3 的验收内容。
            # GC 全局区里 32 KB 的 LOS 槽表同样不需要（没有堆，没有大对象），
            # 只保留到 G_SIZE（含行号槽）为止。
            from .heap_rt import G_SIZE
            data = {G_SYM: b"\0" * (G_SIZE + 8),
                    MOD_G_SYM: b"\0" * mod_size,
                    OS_ARGS_SYM: b"\0" * 16}       # [0]=argc, [8]=argv
            from .elf64 import link_elf
            try:
                if self.kernel:
                    # 内核：32 位 ELF 容器（Multiboot 规定）+ 64 位机器码。
                    # 入口是 32 位引导前缀；文本段必须落在 base+0x1000。
                    from .elf64 import link_elf32_kernel
                    base0 = self.base if self.base is not None else 0x100000
                    return link_elf32_kernel(self.asm, rdata, data,
                                             "_kentry32", base0)
                return link_elf(self.asm, rdata, data, "_start", compact=True,
                                **self._base_kw())
            except ValueError as e:
                msg = str(e)
                if "未定义符号" not in msg:
                    raise
                sym = msg.split("未定义符号:")[-1].strip()
                raise ImporException(
                    "BackendError",
                    "裸机档没有运行时，用不到 %s；这条程序需要堆或 GC"
                    "（list/dict/类实例/字符串拼接超出编译期折叠范围都属于这一类）。"
                    "`impor run` 或普通 `--elf` 可跑。" % sym, 0)
        data = {G_SYM: b"\0" * G_TOTAL, MOD_G_SYM: b"\0" * mod_size,
                "__diag": b"\0" * 65536, "__diag_n": b"\0" * 8,
                "__miss_n": b"\0" * 8, "__miss_buf": b"\0" * 4096,
                "__gc_count": b"\0" * 8, "__bad_gc": b"\0" * 8,
                "__bad_elems": b"\0" * 8, "__bad_expect": b"\0" * 8,
                "__bad_actual": b"\0" * 8,
                "__trace": b"\0" * 32768, "__trace_n": b"\0" * 8,
                "__ltrace": b"\0" * 8192, "__ltrace_n": b"\0" * 8,
                "__dtrace": b"\0" * 8192, "__dtrace_n": b"\0" * 8,
                "__dangling": b"\0" * 8192, "__dangling_n": b"\0" * 8,
                "__freed2": b"\0" * 8192, "__freed2_n": b"\0" * 8,
                "__fbmiss": b"\0" * 8192, "__fbmiss_n": b"\0" * 8,
                "__snap2": b"\0" * 32768, "__snap2_n": b"\0" * 8,
                "__snap2_r": b"\0" * 32768, "__snap2_rn": b"\0" * 8,
                "__snap2_mem": b"\0" * 65536, "__snap2_seg": b"\0" * 8,
                "__reuse": b"\0" * 16384, "__reuse_n": b"\0" * 8,
                "__volsave": b"\0" * 64,
                "__swcheck": b"\0" * 4096,
                # 5.20.0：_start/__start 把 argc/argv 抄进这里，os_argc/os_argv 读它。
                # 原先只有裸机档有这两个槽，于是同一句 os_argc() 在 --elf 下报"不可用"；
                # 加载器自己就是普通 --elf，这个洞必须先补上。
                OS_ARGS_SYM: b"\0" * 16}
        if self.target == "linux":
            from .elf64 import link_elf
            return link_elf(self.asm, rdata, data, "__start", **self._base_kw())
        imports = {"kernel32.dll": [
            "GetStdHandle", "WriteFile", "ExitProcess", "VirtualAlloc",
            "VirtualFree",
            "MultiByteToWideChar",
            # 5.10.0 系统内建
            "GetFileAttributesW", "MoveFileW", "GetModuleFileNameW",
            "GetCommandLineW", "CreateFileW", "ReadFile", "GetFileSizeEx",
            "CloseHandle", "CreateProcessW", "WaitForSingleObject",
            "GetExitCodeProcess", "WideCharToMultiByte",
            "GetCurrentDirectoryW", "GetLastError"],
            "shell32.dll": ["CommandLineToArgvW"]}
        # 5.8.0：把常量 ffi_call 烘焙出来的 DLL 并入导入表（保持基础集合）
        for dll, funcs in self.ffi_imports.items():
            bucket = imports.setdefault(dll, [])
            for fn in funcs:
                if fn not in bucket:
                    bucket.append(fn)
        _pe, _syms = link_exe(self.asm, rdata, imports, "__start", data=data,
                              return_symbols=True)
        self.symbol_rva = _syms
        return _pe

    # ---------- 5.8.0：常量 ffi_call 烘焙 ----------
    def _ffi_defs(self, fn):
        """函数体内 SSA 名 -> 定义指令（只看第一次定义）。"""
        d = {}
        for ins in fn.body:
            if ins.args and isinstance(ins.args[0], str) and ins.args[0] not in d:
                d[ins.args[0]] = ins
        return d

    def _ffi_const(self, x, defs, depth=0):
        """把 IR 操作数解析成编译期常量（标量或常量列表）。解析不出返回哨兵。"""
        if isinstance(x, Lit):
            return x.value, None
        if isinstance(x, str):
            ins = defs.get(x)
            if ins is None or depth > 2:
                return _FFI_UNKNOWN, None
            if ins.op == "CONST":
                return ins.args[1].value, ins
            if ins.op == "LIST":
                items = []
                for sub in ins.args[1:]:
                    v, _ = self._ffi_const(sub, defs, depth + 1)
                    if v is _FFI_UNKNOWN:
                        return _FFI_UNKNOWN, ins
                    items.append(v)
                return items, ins
        return _FFI_UNKNOWN, None

    def _collect_ffi(self):
        """先扫描一遍 IR，把常量形式的 ffi_call 全部烘焙成导入表条目。"""
        if self.target != "win":
            return
        for fn in self.order:
            defs = self._ffi_defs(fn)
            nstr = 0
            nret = 0
            for idx, ins in enumerate(fn.body):
                if ins.op != "CALL" or ins.args[1] != "ffi_call":
                    continue
                desc = self._parse_ffi(ins, defs)
                desc["wj"] = nstr
                nstr += desc["nstr"]
                # 返回字符串且参数已改调 W 版：返回值是 LPWSTR，要自己转回 UTF-8
                if desc["wide"] and desc["ret"] in ("str", "cstr", "char*"):
                    self.ffi_ret_map[(fn.name, idx)] = nret
                    nret += 1
                self.ffi_desc[id(ins)] = desc
                for d in desc["skip"]:
                    if d is not None:
                        self.ffi_skip.add(id(d))
                bucket = self.ffi_imports.setdefault(desc["dll"], [])
                if desc["sym"] not in bucket:
                    bucket.append(desc["sym"])
            if nstr:
                self.ffi_str_count[fn.name] = nstr
            if nret:
                self.ffi_ret_count[fn.name] = nret

    _FFI_ARG_TYPES = frozenset({
        "int", "bool", "i32", "int32", "float", "str", "cstr", "ptr", "addr", "void"})

    def _parse_ffi(self, ins, defs):
        aa = ins.args
        ln = ins.lineno
        bad_msg = ("原生后端的 ffi_call 要求库名、函数名、返回类型、参数类型表都是编译期"
                   "常量（第 %s 行）；参数值本身可以是变量。要按运行时决定的库名/函数名"
                   "调用，请改用 `impor run`" % ln)
        lib, _ = self._ffi_const(aa[2], defs) if len(aa) > 2 else (_FFI_UNKNOWN, None)
        fname, _ = self._ffi_const(aa[3], defs) if len(aa) > 3 else (_FFI_UNKNOWN, None)
        aops, args_ins = self._ffi_ops(aa[4], defs) if len(aa) > 4 else (None, None)
        ret, _ = self._ffi_const(aa[5], defs) if len(aa) > 5 else ("int", None)
        types, types_ins = self._ffi_const(aa[6], defs) if len(aa) > 6 \
            else ([], None)
        if (lib is _FFI_UNKNOWN or fname is _FFI_UNKNOWN or aops is None
                or ret is _FFI_UNKNOWN or types is _FFI_UNKNOWN
                or not isinstance(types, (list, tuple))):
            raise ImporException("BackendError", bad_msg, ln)
        dll = os.path.basename(str(lib)).lower()
        if not dll.endswith(".dll"):
            dll += ".dll"
        sym = str(fname)
        wide = False
        if len(sym) > 1 and sym.endswith("A"):
            # Win32 的 A 版（ANSI）在中文系统上用 UTF-8 会乱码：统一改调 W 版，
            # 并把字符串参数在运行时转成 UTF-16。
            sym = sym[:-1] + "W"
            wide = True
        elif sym.endswith("W"):
            wide = True
        tl = [str(t).lower() for t in types]
        if len(tl) < len(aops):
            tl += ["int"] * (len(aops) - len(tl))
        for t in tl:
            if t not in self._FFI_ARG_TYPES:
                raise ImporException(
                    "BackendError",
                    "原生后端不认识 ffi_call 的参数类型 %s（第 %s 行）；"
                    "支持 int/bool/i32/float/str/cstr/ptr/addr" % (t, ln), ln)
        if len(aops) > 8:
            raise ImporException(
                "BackendError", "原生后端的 ffi_call 最多 8 个参数（第 %s 行）" % ln, ln)
        rt = str(ret).lower()
        if rt == "float":
            raise ImporException(
                "BackendError",
                "原生后端暂不支持浮点返回值（第 %s 行）；请改用 `impor run`" % ln, ln)
        nstr = sum(1 for t in tl if t in ("str", "cstr")) if wide else 0
        return {
            "dll": dll,
            "sym": sym,
            "args": list(aops),
            "types": tl,
            "ret": rt,
            "wide": wide,
            "nstr": nstr,
            "skip": [args_ins, types_ins],
        }

    def _ffi_ops(self, x, defs):
        """取出参数表的操作数列表（每个元素可以是 Lit，也可以是 SSA 名）。"""
        if isinstance(x, str):
            ins = defs.get(x)
            if ins is not None and ins.op == "LIST":
                return list(ins.args[1:]), ins
        if isinstance(x, Lit) and isinstance(x.value, (list, tuple)):
            return [Lit(v) for v in x.value], None
        return None, None

    def _emit_ffi_call(self, ins, fn):
        """发射一次 Win64 原生调用：参数先求值进暂存区，再统一装进寄存器与栈槽。"""
        a = self.asm
        desc = self.ffi_desc[id(ins)]
        dst = ins.args[0]
        # 暂存区与宽字符缓冲一律用 rbp 相对寻址：它们在帧里位于 strbuf 之下、
        # 且不再和调用区（[rsp..rsp+call_area)）抢地址。老写法用 rsp + ca + GAP，
        # 实际指到 slot/strbuf 那片内存上，会把还在用的变量写坏（5.8 的 0xC0000005 根源）。
        tmp = lambda i: self._ffi_tmp_disp(i, fn)
        wbuf = lambda j: self._ffi_wbuf_disp(j, fn)
        args, types, wide = desc["args"], desc["types"], desc["wide"]
        wj = desc["wj"]

        # 阶段 A：参数求值（字符串参数按需转 UTF-16），全部落到暂存区
        # 参数既可以是字面量也可以是变量：统一的 _load_* 系列两者都认。
        for i, (x, t) in enumerate(zip(args, types)):
            if t == "float":
                self._load_numeric_to_xmm(x, XMM0, fn.name)
                a.movq_rr_xmm(T_R10, XMM0)
                a.store(T_R10, self.rbp, tmp(i))
                continue
            if t in ("str", "cstr"):
                self._load_operand(x, T_R10, fn.name)
                a.store(T_R10, self.rbp, tmp(i))
                if wide:
                    # MultiByteToWideChar(CP_UTF8, 0, utf8, -1, wbuf, 260)
                    a.mov_imm32(T_RCX, 65001)
                    a.xor_rr(T_RDX, T_RDX)
                    a.load(T_R8, self.rbp, tmp(i))
                    a.mov_imm64(T_R9, 0xFFFFFFFFFFFFFFFF)
                    a.lea_mem(T_R10, self.rbp, wbuf(wj))
                    a.store(T_R10, REG["rsp"], 32)
                    a.mov_imm32(T_R10, 260)
                    a.store(T_R10, REG["rsp"], 40)
                    a.call_rip("MultiByteToWideChar")
                    a.lea_mem(T_R10, self.rbp, wbuf(wj))
                    a.store(T_R10, self.rbp, tmp(i))
                    wj += 1
                continue
            self._load_operand(x, T_R10, fn.name)
            a.store(T_R10, self.rbp, tmp(i))

        # 阶段 B：按 Win64 约定装参数（整数/浮点各自计数，超 4 个上栈）
        gp_regs = [REG["rcx"], REG["rdx"], REG["r8"], REG["r9"]]
        gp_n = fp_n = stk = 0
        for i, t in enumerate(types):
            if t == "float":
                if fp_n < 4:
                    a.movsd_load(fp_n, self.rbp, tmp(i))
                else:
                    a.load(T_R10, self.rbp, tmp(i))
                    a.store(T_R10, REG["rsp"], 32 + 8 * stk)
                    stk += 1
                fp_n += 1
            else:
                if gp_n < 4:
                    a.load(gp_regs[gp_n], self.rbp, tmp(i))
                else:
                    a.load(T_R10, self.rbp, tmp(i))
                    a.store(T_R10, REG["rsp"], 32 + 8 * stk)
                    stk += 1
                gp_n += 1

        a.call_rip(desc["sym"])

        rt = desc["ret"]
        if rt == "void":
            return
        alloc = self.info[fn.name][0]
        if not (isinstance(dst, str) and dst in alloc):
            return                      # 返回值没人用：连字符串都不必造
        if rt in ("str", "cstr", "char*"):
            self._emit_ffi_str_result(dst, ins, fn, desc)
            return
        self._store_to(dst, T_RAX, fn.name)

    def _emit_ffi_str_result(self, dst, ins, fn, desc):
        """ffi 返回 C 字符串：转成托管字符串（wide 的先 WideCharToMultiByte 回 UTF-8）。"""
        a = self.asm
        if desc["wide"]:
            k = self.ffi_ret_map[(fn.name, fn.body.index(ins))]
            d = self._ffi_ret_disp(k, fn)
            frame = self._sys_call_enter(4)
            a.mov_rr(T_R8, T_RAX)              # lpWideCharStr
            a.mov_imm32(T_RCX, 65001)          # CP_UTF8
            a.xor_rr(T_RDX, T_RDX)             # dwFlags
            a.mov_imm64(T_R9, 0xFFFFFFFFFFFFFFFF)  # cchWideChar=-1
            a.lea_mem(T_R10, self.rbp, d)
            a.store(T_R10, REG["rsp"], 32)     # lpMultiByteStr
            a.mov_imm32(T_R10, FFI_RET_BUF)
            a.store(T_R10, REG["rsp"], 40)     # cbMultiByte
            a.xor_rr(T_R10, T_R10)
            a.store(T_R10, REG["rsp"], 48)     # lpDefaultChar=NULL
            a.store(T_R10, REG["rsp"], 56)     # lpUsedDefaultChar=NULL
            a.call_rip("WideCharToMultiByte")
            a.lea_mem(T_RCX, self.rbp, d)
            a.call("__rt_str_new")
            self._sys_call_leave(frame)
        else:
            a.mov_rr(T_RCX, T_RAX)
            a.call("__rt_str_new")
        self._store_to(dst, T_RAX, fn.name)

    # ---------- 边界检查 ----------
    def _precheck(self):
        for fn in self.order:
            for ins in fn.body:
                if ins.op not in NATIVE_SUPPORTED_OPS:
                    raise ImporException(
                        "BackendError",
                        "原生后端暂不支持指令 %s（%s，第 %s 行）；请改用 `impor run`"
                        % (ins.op, fn.name, ins.lineno), ins.lineno)
                if (ins.op == "CALL" and ins.args[1] not in self.fnset
                        and ins.args[1] not in NATIVE_BUILTINS
                        and id(ins) not in self.ffi_desc):
                    raise ImporException(
                        "BackendError",
                        "原生后端暂不支持内建调用 %s（第 %s 行）；请改用 `impor run`"
                        % (ins.args[1], ins.lineno), ins.lineno)

    def _operand_type(self, x, fname):
        if isinstance(x, str):
            if x in optc.KNOWN_GLOBALS:
                return _lit_type(optc.KNOWN_GLOBALS[x])
            if x in self.mod_global_names and x not in self.local_names.get(fname, ()):
                return self.global_type.get(x, T_UNKNOWN)
            return self.envs[fname].get(x, T_UNKNOWN)
        return _lit_type(x.value)

    # ---------- 寄存器分配（复用 optc 内核） ----------
    def _alloc_all(self):
        # 每个函数自身的局部名字集合（参数 + 函数内 STORE local 目标）。
        # 用于在名字解析时遮蔽同名模块全局变量：函数内局部变量即使与全局
        # 同名，也必须走本函数栈槽，而不是 __mod_globals。main 不遮蔽
        # （其 local 即模块全局，应走 __mod_globals 固定槽）。
        self.local_names = {}
        for fn in self.order:
            if fn.is_main:
                self.local_names[fn.name] = set()
                continue
            names = set(fn.params)
            for _ins in fn.body:
                if (_ins.op == "STORE" and len(_ins.args) >= 2
                        and _ins.args[1] == "local"
                        and isinstance(_ins.args[0], str)):
                    names.add(_ins.args[0])
            self.local_names[fn.name] = names
        for fn in self.order:
            body = fn.body
            _, bounds, succ, _ = optc.build_cfg(body)
            _, live_out = optc.liveness(body, bounds, succ)
            intervals = optc.live_intervals(body, bounds, live_out)
            alloc, slot_count = optc.linear_scan(intervals, fn.params)
            has_print = any(i.op == "PRINT" for i in body)
            # 浮点 SSA 名（类型推断为 float）独立分配 8 字节栈槽，不进整数寄存器
            float_names = sorted(
                nm for nm, ty in self.envs[fn.name].items() if ty == T_FLOAT)
            float_alloc = {nm: k for k, nm in enumerate(float_names)}
            self.info[fn.name] = (alloc, slot_count, has_print, float_alloc)
            # 调用区：shadow32 + 栈参数（第5+ 每个 8 字节），16 对齐
            max_stack = 0
            for ins in body:
                if ins.op == "CALL":
                    desc = self.ffi_desc.get(id(ins))
                    nargs = len(desc["args"]) if desc else (len(ins.args) - 2)
                    max_stack = max(max_stack, nargs - 4)
            self.call_area[fn.name] = _align16(32 + 8 * max(0, max_stack))
            # 内建字符串结果缓冲：每个 str/to_str/chr 调用点独立一个，避免结果互相覆盖
            sb = 0
            for idx, ins in enumerate(body):
                if (ins.op == "CALL" and ins.args[1] in ("str", "to_str", "chr")):
                    self.strbuf_map[(fn.name, idx)] = sb
                    sb += 1
            self.strbuf_count[fn.name] = sb
            # 5.10.0：系统内建宽字符缓冲，按调用点顺序分配起始索引
            wtotal = 0
            for idx, ins in enumerate(body):
                if ins.op == "CALL" and ins.args[1] in SYS_WIDE_BUILTINS:
                    self.sys_wbuf_map[(fn.name, idx)] = wtotal
                    wtotal += _sys_wbuf_count(ins.args[1])
            self.sys_wbuf_count[fn.name] = wtotal

    def _work_size(self, fn):
        _, slot_count, has_print, float_alloc = self.info[fn.name]
        # 工作区（push 非易失之后）：spill + 浮点槽 + intbuf + 内建字符串缓冲 + ffi + 系统区 + 调用区
        size = 8 * slot_count + 8 * len(float_alloc)
        if has_print:
            size += 32                      # intbuf（兼 dtoa 输出缓冲）
        size += STRBUF_SIZE * self.strbuf_count[fn.name]
        # 5.8.0：常量 ffi_call 的暂存区与宽字符缓冲（只在用到 ffi 的函数里预留）
        nstr = self.ffi_str_count.get(fn.name, 0)
        if nstr:
            size += FFI_GAP + FFI_TMP_SIZE + FFI_WBUF_SIZE * nstr
        nret = self.ffi_ret_count.get(fn.name, 0)
        if nret:
            size += FFI_RET_BUF * nret
        # 5.10.0：系统内建宽字符工作区（通用暂存 + 每缓冲 520）
        wcnt = self.sys_wbuf_count.get(fn.name, 0)
        if wcnt:
            size += SYS_TMP_BYTES + SYS_WBUF_BYTES * wcnt
        # 调用区必须紧贴 rsp：[rsp+0..32) 是 shadow，之后是第 5+ 个栈参数，
        # 所以它要排在帧的最底部（其余区域全部 rbp 相对寻址，不吃 rsp 的正偏移）。
        size += self.call_area[fn.name]
        return _align16(size)

    def _ffi_base_disp(self, fn):
        """ffi 暂存区最低地址的负偏移（块内向高地址增长）。"""
        _, slot_count, has_print, float_alloc = self.info[fn.name]
        base = PUSH_BYTES + 8 * slot_count + 8 * len(float_alloc)
        if has_print:
            base += 32
        base += STRBUF_SIZE * self.strbuf_count[fn.name]
        nstr = self.ffi_str_count.get(fn.name, 0)
        if nstr:
            base += FFI_GAP + FFI_TMP_SIZE + FFI_WBUF_SIZE * nstr
        nret = self.ffi_ret_count.get(fn.name, 0)
        if nret:
            base += FFI_RET_BUF * nret
        return -base

    def _ffi_tmp_disp(self, i, fn):
        """参数暂存槽 i（8 字节）的负偏移（自块底向上）。"""
        return self._ffi_base_disp(fn) + 8 * i

    def _ffi_wbuf_disp(self, j, fn):
        """宽字符缓冲 j 的负偏移（自块底向上；MultiByteToWideChar 向高地址写）。"""
        return self._ffi_base_disp(fn) + FFI_TMP_SIZE + FFI_WBUF_SIZE * j

    def _ffi_ret_disp(self, k, fn):
        """返回值 UTF-8 回写缓冲 k 的负偏移。"""
        nstr = self.ffi_str_count.get(fn.name, 0)
        return (self._ffi_base_disp(fn) + FFI_TMP_SIZE
                + FFI_WBUF_SIZE * nstr + FFI_RET_BUF * k)

    def _float_disp(self, k, fname):
        _, slot_count, _, _ = self.info[fname]
        return -(PUSH_BYTES + 8 * slot_count + 8 * (k + 1))

    def _intbuf_disp(self, fn):
        _, slot_count, has_print, float_alloc = self.info[fn.name]
        base = PUSH_BYTES + 8 * slot_count + 8 * len(float_alloc)
        if has_print:
            base += 32
        return -(base + 32)

    def _strbuf_disp(self, k, fn):
        _, slot_count, has_print, float_alloc = self.info[fn.name]
        base = PUSH_BYTES + 8 * slot_count + 8 * len(float_alloc)
        if has_print:
            base += 32
        return -(base + STRBUF_SIZE * (k + 1))

    # ---------- 5.10.0 系统内建工作区偏移 ----------
    def _sys_base_disp(self, fn):
        """系统宽字符工作区最低地址的负偏移（位于 ffi 区之下、调用区之上）。"""
        _, slot_count, has_print, float_alloc = self.info[fn.name]
        base = PUSH_BYTES + 8 * slot_count + 8 * len(float_alloc)
        if has_print:
            base += 32
        base += STRBUF_SIZE * self.strbuf_count[fn.name]
        nstr = self.ffi_str_count.get(fn.name, 0)
        if nstr:
            base += FFI_GAP + FFI_TMP_SIZE + FFI_WBUF_SIZE * nstr
        wcnt = self.sys_wbuf_count.get(fn.name, 0)
        if wcnt:
            base += SYS_TMP_BYTES + SYS_WBUF_BYTES * wcnt
        return -base

    def _sys_tmp_disp(self, k, fn):
        """通用暂存槽 k（8 字节）的负偏移（自块底向上）。"""
        return self._sys_base_disp(fn) + 8 * k

    def _sys_wbuf_disp(self, j, fn):
        """宽字符缓冲 j 的负偏移（自块底向上；函数向高地址写）。"""
        return self._sys_base_disp(fn) + SYS_TMP_BYTES + SYS_WBUF_BYTES * j

    def _sys_call_enter(self, n_stack_args):
        """临时压低一个 Win64 调用帧（shadow32 + 栈参数），返回帧大小（16 对齐）。

        系统工作区用 rbp 相对寻址，不受 rsp 临时变化影响；栈参数在新帧的 [rsp+32+8i]。
        """
        frame = _align16(32 + 8 * n_stack_args)
        self.asm.sub_rsp(frame)
        return frame

    def _sys_call_leave(self, frame):
        self.asm.add_rsp(frame)

    def _sys_to_wide(self, src, wbuf_disp, fn, n_wide=260):
        """把一个 UTF-8 操作数 src 转成 UTF-16，写入 rbp 相对的宽字符缓冲。"""
        a = self.asm
        frame = self._sys_call_enter(2)
        a.mov_imm32(T_RCX, 65001)              # CP_UTF8
        a.xor_rr(T_RDX, T_RDX)                 # dwFlags=0
        self._load_operand(src, T_R8, fn.name)  # lpMultiByteStr
        a.mov_imm64(T_R9, 0xFFFFFFFFFFFFFFFF)  # cbMultiByte=-1（整串含 NUL）
        a.lea_mem(T_R10, self.rbp, wbuf_disp)
        a.store(T_R10, REG["rsp"], 32)         # lpWideCharStr
        a.mov_imm32(T_R10, n_wide)
        a.store(T_R10, REG["rsp"], 40)         # cchWideChar
        a.call_rip("MultiByteToWideChar")
        self._sys_call_leave(frame)

    # ---------- 操作数加载 ----------
    def _load_const(self, dst, v):
        if isinstance(v, bool):
            self.asm.mov_imm32(dst, 1 if v else 0)
        elif isinstance(v, int):
            if 0 <= v <= 0xFFFFFFFF:
                self.asm.mov_imm32(dst, v)
            else:
                self.asm.mov_imm64(dst, v)
        elif isinstance(v, str):
            self.asm.lea_rip(dst, self.pool.get(v))
        elif v is None:
            self.asm.mov_imm32(dst, 0)

    def _type_size_of(self, op):
        """sizeof 的求值核心：标量类型表 → struct 布局表 → None（未知）。"""
        name = _const_str(op)
        if name is None:
            return None
        if name in _TYPE_BYTES:
            return _TYPE_BYTES[name]
        cls = self.module.class_by_name(name)
        if cls is not None and cls.is_struct:
            return cls.byte_size()
        return None

    def _next_mem_label(self):
        self._mem_seq = getattr(self, "_mem_seq", 0) + 1
        return self._mem_seq

    def _load_operand(self, x, dst, fname):
        if isinstance(x, str) and x in self.mod_global_names \
                and x not in self.local_names.get(fname, ()):
            # 模块级全局：从 __mod_globals 固定槽读取
            self.asm.lea_rip(dst, MOD_G_SYM)
            self.asm.load(dst, dst, 8 * self.global_slot[x])
            return
        if isinstance(x, str):
            if x in optc.KNOWN_GLOBALS:
                self._load_const(dst, optc.KNOWN_GLOBALS[x])
                return
            alloc, _, _, _ = self.info[fname]
            loc = alloc[x]
            if loc[0] == "r":
                src = REAL_REGS[loc[1]]
                if src != dst:
                    self.asm.mov_rr(dst, src)
            else:
                self.asm.load(dst, self.rbp, _spill_disp(loc[1]))
        else:
            self._load_const(dst, x.value)

    def _store_to(self, name, src, fname):
        if isinstance(name, str) and name in self.mod_global_names \
                and name not in self.local_names.get(fname, ()):
            # 模块级全局：写入 __mod_globals 固定槽（R11 做基址，src 为 R10 不冲突）
            self.asm.lea_rip(T_R11, MOD_G_SYM)
            self.asm.store(src, T_R11, 8 * self.global_slot[name])
            return
        alloc, _, _, _ = self.info[fname]
        loc = alloc[name]
        if loc[0] == "r":
            dst = REAL_REGS[loc[1]]
            if dst != src:
                self.asm.mov_rr(dst, src)
        else:
            self.asm.store(src, self.rbp, _spill_disp(loc[1]))

    # ---------- 浮点操作数 ----------
    def _load_float_operand(self, x, xmm, fname):
        a = self.asm
        if isinstance(x, str) and x in self.mod_global_names \
                and x not in self.local_names.get(fname, ()):
            a.lea_rip(T_R11, MOD_G_SYM)
            a.movsd_load(xmm, T_R11, 8 * self.global_slot[x])
            return
        if isinstance(x, str):
            _, _, _, float_alloc = self.info[fname]
            k = float_alloc[x]
            a.movsd_load(xmm, self.rbp, self._float_disp(k, fname))
        else:
            a.movsd_load_rip(xmm, self.fpool.get(x.value))

    def _store_float(self, name, xmm, fname):
        if isinstance(name, str) and name in self.mod_global_names \
                and name not in self.local_names.get(fname, ()):
            self.asm.lea_rip(T_R11, MOD_G_SYM)
            self.asm.movsd_store(xmm, T_R11, 8 * self.global_slot[name])
            return
        _, _, _, float_alloc = self.info[fname]
        k = float_alloc[name]
        self.asm.movsd_store(xmm, self.rbp, self._float_disp(k, fname))

    def _load_numeric_to_xmm(self, x, xmm, fname):
        # 浮点直接载入；整数先入 GPR 再 cvtsi2sd
        if self._operand_type(x, fname) == T_FLOAT:
            self._load_float_operand(x, xmm, fname)
        else:
            self._load_operand(x, T_R10, fname)
            self.asm.cvtsi2sd(xmm, T_R10)

    # ---------- 运行时例程 ----------
    def _emit_kernel_boot(self):
        """在文本段最前面铺 Multiboot 头 + GDT + 32 位入口。

        位置必须固定：Multiboot 头要落在文件前 8192 字节内且 4 字节对齐，
        而 GDT 指针与远跳目标都是绝对地址，只能由"文本段从 base+0x1000 开始"
        这个约定算出来。
        """
        from . import kern_rt
        a = self.asm
        base = self.base if self.base is not None else kern_rt.KERN_BASE
        text_vaddr = base + 0x1000
        a.raw(kern_rt.multiboot_header())
        a.raw(kern_rt.gdt_bytes(text_vaddr))
        a.label("_kentry32")
        stub, disp_off = kern_rt.entry32_bytes(text_vaddr)
        # 远跳目标（_kstart64 的绝对地址）要等到 _emit_start 发完才知道，先记位置
        self._k64_patch = len(a.buf) + disp_off
        a.raw(stub)
        # 任务蹦床：落在文本段固定偏移 0x100（= base + 0x1100），
        # 好让 Impor 源码能用常量算出"新任务的返回地址"。
        # 只有模块里定义了 ktask 才发，别的内核用例不受影响。
        # 函数名在 IR 里带参数类型后缀（ktask__i），所以按前缀找
        task_fn = None
        for _fn in getattr(self.module, "funcs", ()):
            if _fn.name == "ktask" or _fn.name.startswith("ktask__"):
                task_fn = _fn.name
                break
        if task_fn is not None:
            while a.here() < kern_rt.TASK_TRAMP_OFF:
                a.raw(b"\x90")
            if a.here() != kern_rt.TASK_TRAMP_OFF:
                raise ImporException("BackendError", "引导前缀过长，占用了任务蹦床位置", 0)
            a.label("_task_tramp")
            a.call(self._fn_label(task_fn))
            a.raw(kern_rt.halt_bytes())
        # 上下文切换子程序：任何内核用例都可能用（并发是通用能力）。
        a.label("__ctx_switch")
        a.raw(kern_rt.ctx_switch_bytes())
        # 中断/异常入口桩：只有模块里定义了 k_irq 才发（其他内核用例不背这份体积）。
        irq_fn = None
        for _fn in getattr(self.module, "funcs", ()):
            if _fn.name == "k_irq" or _fn.name.startswith("k_irq__"):
                irq_fn = _fn.name
                break
        if irq_fn is not None:
            for vec in kern_rt.ISR_VECTORS:
                self._emit_isr_stub(vec, irq_fn)
            # 5.30.0（S7）：SYSCALL 入口。和中断桩一起发，因为两者共用 k_irq
            # 和同一套帧布局——少发一个，syscall_enable() 就会指到空地址上。
            self._emit_syscall_entry(irq_fn)

    def _emit_syscall_entry(self, irq_fn):
        """发 SYSCALL 入口桩（LSTAR 指向这里）。

        与中断桩最大的差别：硬件不帮忙。SYSCALL 进来时
        RSP 还是用户的、帧一个字都没压，只有 RCX=返回地址、R11=用户 RFLAGS
        是白送的；RFLAGS 里的位按 FMASK 被清掉（IF 这样才保证不会被打断）。

        所以这里手工补三件事，且顺序不能动：
        1. 先存用户 RSP（换栈之后就再也拿不到了）；
        2. 换到内核栈（从 SYSCALL_KSP 取，中断那条路是硬件读 TSS.rsp0）；
        3. 按「和中断帧一模一样」的 168 字节布局把 ss/rsp/rflags/cs/rip 铺上去，
           这样 k_irq 和 iretq 都不用知道这次是 int 0x80 还是 syscall。
        """
        from . import kern_rt as _k

        a = self.asm
        a.label("_syscall_entry")
        a.raw(b"\x48\x89\x24\x25" + struct.pack("<I", _k.SYSCALL_URSP))
        a.raw(b"\x48\x8B\x24\x25" + struct.pack("<I", _k.SYSCALL_KSP))
        # iretq 帧尾，从高地址往低地址压：ss → rsp → rflags → cs → rip
        a.push_imm32(_k.SEL_UDATA)
        a.raw(b"\xFF\x34\x25" + struct.pack("<I", _k.SYSCALL_URSP))   # push [URSP]
        a.push(REG["r11"])              # 硬件留的用户 RFLAGS
        a.push_imm32(_k.SEL_UCODE)
        a.push(REG["rcx"])              # 硬件留的返回地址
        a.raw(b"\x6A\x00")              # 假错误码：和中断帧对齐，退出时一起抹掉
        for reg in ("rax", "rcx", "rdx", "rsi", "rdi",
                    "r8", "r9", "r10", "r11"):
            a.push(REG[reg])
        for reg in ("rbx", "rbp", "r12", "r13", "r14", "r15"):
            a.push(REG[reg])
        a.mov_rr(REG["r11"], REG["rsp"])
        a.mov_imm32(REG["r10"], _k.IRQ_FRAME)
        a.store(REG["r11"], REG["r10"], 0)
        a.mov_imm32(REG["r11"], _k.SYSCALL_VEC)
        a.mov_imm32(REG["r10"], _k.IRQ_VEC)
        a.store(REG["r11"], REG["r10"], 0)
        a.call(self._fn_label(irq_fn))
        a.mov_rr(REG["rsp"], REG["rax"])
        # 这里不做 fxsave/fxrstor：syscall 是被调用方主动进来的，不是抢占，
        # 用户的 XMM 还热在寄存器里，存了反而多一次 512 字节的账。
        for reg in ("r15", "r14", "r13", "r12", "rbp", "rbx"):
            a.pop(REG[reg])
        for reg in ("r11", "r10", "r9", "r8", "rdi", "rsi", "rdx", "rcx", "rax"):
            a.pop(REG[reg])
        a.add_rsp(8)
        a.iretq()

    def _emit_isr_stub(self, vec, irq_fn):
        """发一个中断入口桩：统一压假错误码 → 压调用者保存寄存器 → 调 k_irq
        → 用它返回的栈指针继续 → 弹寄存器 → iretq。

        为什么要把"压假错误码"放在最前：CPU 对 #PF/#GP/#DF 会自己压一个错误码，
        对时钟中断不会。桩里统一成"有错误码"的形状，后面的偏移才是一个常数；
        不需要错误码的向量补一个 0，退出时无差别 `add rsp, 8` 抹掉。
        """
        from . import kern_rt as _k

        a = self.asm
        a.label("_isr_%d" % vec)
        if vec not in _k.ERR_CODE_VECTORS:
            a.raw(b"\x6A\x00")                  # 没有 CPU 错误码的向量补一个 0
        for reg in ("rax", "rcx", "rdx", "rsi", "rdi",
                    "r8", "r9", "r10", "r11"):
            a.push(REG[reg])
        # 被调用者保存寄存器也必须进帧。Impor 的局部量走 rbp 寻址、循环不变量
        # 常常缓存进 r15 之类；如果帧里没有它们，换栈 iretq 到另一条流时，
        # 那条流会带着"别人"的 rbp 继续跑——它的局部量会读到另一条流的槽位。
        for reg in ("rbx", "rbp", "r12", "r13", "r14", "r15"):
            a.push(REG[reg])
        # 浮点状态：先按"当前是哪条流"存进它自己的 FXSAVE 区。
        # 位置必须在调 k_irq 之前——k_irq 一旦用上浮点，任务的值就已经被踩了。
        self._emit_fx_area(save=True)
        # 帧指针 + 向量号写进固定槽（r11 已存档，可以随便用）
        a.mov_rr(REG["r11"], REG["rsp"])
        a.mov_imm32(REG["r10"], _k.IRQ_FRAME)
        a.store(REG["r11"], REG["r10"], 0)
        a.mov_imm32(REG["r11"], vec)
        a.mov_imm32(REG["r10"], _k.IRQ_VEC)
        a.store(REG["r11"], REG["r10"], 0)
        a.call(self._fn_label(irq_fn))
        a.mov_rr(REG["rsp"], REG["rax"])          # 切到 k_irq 指定的栈
        # 栈已经换了，cur 也已经被 k_irq 改成"要跑的那条流"，现在恢复它的 XMM。
        # 放在弹寄存器之前：这一步要借 r10/r11 算地址，弹完就借不得了。
        self._emit_fx_area(save=False)
        for reg in ("r15", "r14", "r13", "r12", "rbp", "rbx"):
            a.pop(REG[reg])
        for reg in ("r11", "r10", "r9", "r8", "rdi", "rsi", "rdx", "rcx", "rax"):
            a.pop(REG[reg])
        a.add_rsp(8)                              # 抹掉错误码（有/无都由桩统一了）
        a.iretq()

    def _emit_fx_area(self, save):
        """fxsave / fxrstor 到「当前是哪条流」自己的 512 字节区。

        地址 = FX_BASE + (cur-1)*512，用移位算，不做分支。
        注意：fxrstor 会把整块 512 字节当状态读进来，所以两条流的区在开跑之前
        必须先写成合法的 FPU 状态（FCW=0x037F / MXCSR=0x1F80），否则第一条流
        被换回来时会把垃圾控制字装进 CPU。
        """
        from . import kern_rt as _k

        a = self.asm
        a.mov_imm32(REG["r10"], _k.CUR_SLOT)
        a.load(REG["r10"], REG["r10"], 0)
        a.alu_ri("sub", REG["r10"], 1)
        a.shl_ri(REG["r10"], 9)
        a.mov_imm32(REG["r11"], _k.FX_BASE)
        a.alu_rr("add", REG["r11"], REG["r10"])
        (a.fxsave_reg if save else a.fxrstor_reg)(REG["r11"])

    def _patch_kernel_boot(self):
        """回填 32→64 远跳的绝对目标地址。"""
        import struct as _struct
        from . import kern_rt
        if self._k64_patch < 0:
            raise ImporException("BackendError", "内核引导前缀没有发射", 0)
        if "_kstart64" not in self.asm.labels:
            raise ImporException("BackendError", "内核档缺少 _kstart64", 0)
        base = self.base if self.base is not None else kern_rt.KERN_BASE
        target = base + 0x1000 + self.asm.labels["_kstart64"]
        _struct.pack_into("<I", self.asm.buf, self._k64_patch, target)

    def _base_kw(self):
        """link_elf 的基址参数：没指定就不传，别让默认值在这里再抄一遍。"""
        return {} if self.base is None else {"base": self.base}

    def _emit_runtime(self):
        if self.freestanding:
            # freestanding：只保留"能把一行字送到 stdout"的最小集合。
            # write（系统调用 1）、strlen、整数转字符串——三者都只用栈，不碰堆。
            # 没有 GC、没有堆、没有拼接、没有 Dtoa/Atod、没有调试缓冲。
            self._rt_write()
            self._rt_strlen()
            self._rt_int_to_str()
            self._emit_bare_abort()
            # 检查指令还在产物里，落点必须一起发；不发就是链接期缺符号
            self._emit_divzero_trap()
            self._emit_ovf_trap()
            return
        self._rt_write()
        self._rt_strlen()
        self._rt_int_to_str()
        self._rt_concat()
        DtoaRt(self.asm).emit()
        AtodRt(self.asm).emit()
        BuiltinRt(self.asm, self.target).emit()
        HeapRt(self.asm, self.target, len(self.global_slot)).emit()
        self._emit_divzero_trap()
        self._emit_ovf_trap()

    def _emit_bare_abort(self):
        # 裸机档的 abort：没有 stderr 可写，直接以 1 结束。
        # 这是刻意的取舍——"报错信息"是运行时的责任，而这个档位没有运行时。
        a = self.asm
        a.label("__rt_abort")
        from . import linux_rt
        linux_rt.emit_exit_imm(a, 1)

    def _emit_ovf_trap(self):
        if self.freestanding:
            # 和除零一样：message 不打印（没有写屏前的能力），但落点必须有。
            # 少这一条 label，任何带加减乘的程序都会在链接期报"未定义符号"——
            # 而且错误会伪装成"缺少运行时"，实际是漏发了一个 trap 入口。
            a = self.asm
            a.label("__rt_ovf_trap")
            a.call("__rt_abort")
            return
        a = self.asm
        # RCX 由调用点填好（三种运算各一条消息），这里只负责对齐 + 报错。
        a.label("__rt_ovf_trap")
        a.push(REG["rbp"])
        a.mov_rr(REG["rbp"], REG["rsp"])
        a.alu_ri("and", REG["rsp"], -16)
        a.call("__rt_abort")

    def _emit_divzero_trap(self):
        if self.freestanding:
            # 裸机档不打印消息（没有写屏能力），但检查指令还在，
            # 落点统一指向 __rt_abort。
            a = self.asm
            a.label("__rt_divzero_trap")
            a.call("__rt_abort")
            return
        a = self.asm
        a.label("__rt_divzero_trap")
        # 这个入口是从表达式中间直接 call 过来的，栈对齐不一定满足 Windows x64
        # 的 16 字节要求（ExitProcess 内部不保证容忍错位）。既然必然不返回，
        # 就地把 rsp 对齐再进 __rt_abort，否则表现为"信息打印对了、退出码 0xC0000005"。
        a.push(REG["rbp"])
        a.mov_rr(REG["rbp"], REG["rsp"])
        a.alu_ri("and", REG["rsp"], -16)
        a.lea_rip(T_RCX, M_DIV_ZERO)
        a.call("__rt_abort")

    def _rt_write(self):
        # RCX=buf RDX=len
        a = self.asm
        a.label("__rt_write")
        a.push(self.rbp)
        a.mov_rr(self.rbp, REG["rsp"])
        a.sub_rsp(48)
        a.store(REG["rcx"], self.rbp, -8)
        a.store(REG["rdx"], self.rbp, -16)
        if self.target == "linux":
            from . import linux_rt
            a.load(REG["rsi"], self.rbp, -8)
            a.load(REG["rdx"], self.rbp, -16)
            a.mov_imm32(REG["rax"], linux_rt.SYS_WRITE)
            a.mov_imm32(REG["rdi"], 1)            # stdout
            a.syscall()
        else:
            a.mov_imm64(REG["rcx"], -11)
            a.call_rip("GetStdHandle")
            a.mov_rr(REG["rcx"], REG["rax"])
            a.load(REG["rdx"], self.rbp, -8)
            a.load(REG["r8"], self.rbp, -16)
            a.lea_mem(REG["r9"], self.rbp, -24)
            a.xor_rr(REG["r10"], REG["r10"])
            a.store(REG["r10"], REG["rsp"], 32)
            a.call_rip("WriteFile")
        a.raw(b"\xC9")                      # leave
        a.ret()

    def _rt_strlen(self):
        a = self.asm
        a.label("__rt_strlen")
        a.push(self.rbp)
        a.mov_rr(self.rbp, REG["rsp"])
        a.mov_rr(REG["r10"], REG["rcx"])
        a.xor_rr(REG["r11"], REG["r11"])
        a.label("__rt_strlen_l")
        a.load_byte(REG["r8"], REG["r10"], 0)
        a.test_rr(REG["r8"], REG["r8"])
        a.jcc("je", "__rt_strlen_d")
        a.alu_ri("add", REG["r10"], 1)
        a.alu_ri("add", REG["r11"], 1)
        a.jmp("__rt_strlen_l")
        a.label("__rt_strlen_d")
        a.mov_rr(REG["rax"], REG["r11"])
        a.raw(b"\xC9")
        a.ret()

    def _rt_int_to_str(self):
        a = self.asm
        a.label("__rt_int_to_str")
        a.push(self.rbp)
        a.mov_rr(self.rbp, REG["rsp"])
        a.sub_rsp(48)
        a.store(REG["rdx"], self.rbp, -8)       # 原始 buf
        a.mov_rr(REG["r8"], REG["rdx"])         # 写指针
        a.mov_rr(REG["rax"], REG["rcx"])        # 值
        a.xor_rr(REG["r11"], REG["r11"])        # 数字计数
        a.test_rr(REG["rax"], REG["rax"])
        a.jcc("jns", "__rt_ints_pos")
        a.mov_imm32(REG["r10"], 45)             # '-'
        a.store_byte(REG["r10"], REG["r8"], 0)
        a.alu_ri("add", REG["r8"], 1)
        a.neg(REG["rax"])
        a.label("__rt_ints_pos")
        a.mov_imm32(REG["r10"], 10)
        a.label("__rt_ints_l")
        a.xor_rr(REG["rdx"], REG["rdx"])
        a.udiv(REG["r10"])
        a.alu_ri("add", REG["rdx"], 48)
        a.push(REG["rdx"])
        a.alu_ri("add", REG["r11"], 1)
        a.test_rr(REG["rax"], REG["rax"])
        a.jcc("jne", "__rt_ints_l")
        a.label("__rt_ints_p")
        a.pop(REG["rcx"])
        a.store_byte(REG["rcx"], REG["r8"], 0)
        a.alu_ri("add", REG["r8"], 1)
        a.alu_ri("sub", REG["r11"], 1)
        a.jcc("jne", "__rt_ints_p")
        # 补 NUL 终止符，使结果可作为 C 字符串（strlen / 拼接）使用
        a.xor_rr(REG["r10"], REG["r10"])
        a.store_byte(REG["r10"], REG["r8"], 0)
        a.load(REG["r10"], self.rbp, -8)
        a.mov_rr(REG["rax"], REG["r8"])
        a.alu_rr("sub", REG["rax"], REG["r10"])   # 长度 = 写指针 - 原始buf
        a.raw(b"\xC9")
        a.ret()

    def _rt_concat(self):
        # RCX=left RDX=right：在 GC 堆上分配新串并拼接，RAX=新托管字符串。
        # 结果在堆上而非栈缓冲区，函数可安全返回，且无固定长度上限。
        a = self.asm
        a.label("__rt_concat")
        a.push(self.rbp)
        a.mov_rr(self.rbp, REG["rsp"])
        # 本例行 rep_movsb 会破坏 rsi/rdi（callee-saved，且 rdi 是用户保留寄存器），
        # 必须保存恢复，否则会覆盖调用方活在 rdi 里的变量。
        a.push(REG["rsi"])
        a.push(REG["rdi"])
        a.sub_rsp(64)
        a.store(REG["rcx"], self.rbp, L1)          # left
        a.store(REG["rdx"], self.rbp, L2)          # right
        # 字节长度 left
        a.call("__rt_strlen")
        a.store(REG["rax"], self.rbp, L3)          # llen
        a.load(REG["rcx"], self.rbp, L2)
        a.call("__rt_strlen")
        a.store(REG["rax"], self.rbp, L4)          # rlen
        # total = llen + rlen
        a.load(REG["rcx"], self.rbp, L3)
        a.alu_rr("add", REG["rcx"], REG["rax"])
        a.store(REG["rcx"], self.rbp, L5)          # total
        # gc_alloc(RCX=total, RDX=TAG_STR)；left/right 已在栈槽，GC 保守扫描可保护
        a.mov_imm32(REG["rdx"], TAG_STR)
        a.call("__rt_gc_alloc")                    # RAX = 新用户区
        a.store(REG["rax"], self.rbp, L6)          # newstr
        # 拷贝 left：rsi=left, rdi=newstr, rcx=llen
        a.load(REG["rsi"], self.rbp, L1)
        a.mov_rr(REG["rdi"], REG["rax"])
        a.load(REG["rcx"], self.rbp, L3)
        a.rep_movsb()
        # 拷贝 right：rsi=right, rdi=newstr+llen, rcx=rlen
        a.load(REG["rsi"], self.rbp, L2)
        a.load(REG["rdi"], self.rbp, L6)
        a.load(REG["r9"], self.rbp, L3)
        a.alu_rr("add", REG["rdi"], REG["r9"])
        a.load(REG["rcx"], self.rbp, L4)
        a.rep_movsb()
        # 写 NUL：newstr[total] = 0
        a.load(REG["rdi"], self.rbp, L6)
        a.load(REG["r9"], self.rbp, L5)
        a.xor_rr(REG["r8"], REG["r8"])
        a.store_byte_idx(REG["r8"], REG["rdi"], REG["r9"], 1, 0)
        a.load(REG["rax"], self.rbp, L6)
        a.add_rsp(64)
        a.pop(REG["rdi"])
        a.pop(REG["rsi"])
        a.raw(b"\xC9")
        a.ret()

    # ---------- 函数 ----------
    def _fn_label(self, name):
        return "__fn_" + name

    def _emit_function(self, fn):
        a = self.asm
        work = self._work_size(fn)
        a.label(self._fn_label(fn.name))
        a.push(self.rbp)
        a.mov_rr(self.rbp, REG["rsp"])
        for r in PUSH_REGS:
            a.push(r)
        a.sub_rsp(work)

        # 参数进入保留寄存器（前 4 个）；浮点参数走 XMM0-3。
        # 未在分配结果中出现的参数（函数体未使用）无需落槽，直接忽略。
        arg_regs = [REG["rcx"], REG["rdx"], REG["r8"], REG["r9"]]
        alloc, _, _, float_alloc = self.info[fn.name]
        for i, p in enumerate(fn.params):
            is_fp = self.envs[fn.name].get(p) == T_FLOAT
            if is_fp:
                if p not in float_alloc:
                    continue
                fdisp = self._float_disp(float_alloc[p], fn.name)
                if i < 4:
                    # 浮点实参在 XMM(i)，直接搬到浮点栈槽
                    a.movsd_store(i, self.rbp, fdisp)
                else:
                    # 第5+ 浮点参数在调用方栈区：取 bits 入 GPR 再入 xmm。
                    # 返回地址在 rbp+8，第 i 参数（0-based）= rbp+(16+8i)。
                    a.load(T_R10, self.rbp, 16 + 8 * i)
                    a.movq_xmm_rr(XMM0, T_R10)
                    a.movsd_store(XMM0, self.rbp, fdisp)
            elif p not in alloc:
                continue
            elif i < 4:
                self._store_to(p, arg_regs[i], fn.name)
            else:
                # 第5+ 整数参数在调用方栈区：rbp+(16+8i)
                a.load(REG["r10"], self.rbp, 16 + 8 * i)
                self._store_to(p, REG["r10"], fn.name)

        last_line = 0
        for ins in fn.body:
            if id(ins) in self.ffi_skip:
                continue
            ln = ins.lineno
            if ln and ln != last_line:
                a.lea_rip(T_R10, G_SYM)
                a.store_imm32(T_R10, G_LINE, ln)
                last_line = ln
            self._emit_instr(ins, fn)

        a.label("__ep_" + fn.name)
        a.add_rsp(work)
        for r in reversed(PUSH_REGS):
            a.pop(r)
        a.pop(self.rbp)
        a.ret()

    def _emit_instr(self, ins, fn):
        a = self.asm
        op, aa = ins.op, ins.args
        fname = fn.name

        if op == "LABEL":
            a.label("__lb_%s_%s" % (fname, aa[0]))
        elif op == "CONST":
            if isinstance(aa[1].value, float):
                a.movsd_load_rip(XMM0, self.fpool.get(aa[1].value))
                self._store_float(aa[0], XMM0, fname)
            else:
                self._load_const(T_R10, aa[1].value)
                self._store_to(aa[0], T_R10, fname)
        elif op in ("LOAD", "MOVE"):
            if self._operand_type(aa[1], fname) == T_FLOAT:
                self._load_float_operand(aa[1], XMM0, fname)
                self._store_float(aa[0], XMM0, fname)
            else:
                self._load_operand(aa[1], T_R10, fname)
                self._store_to(aa[0], T_R10, fname)
        elif op == "STORE":
            if self._operand_type(aa[0], fname) == T_FLOAT:
                # 目标为浮点变量：值（int 或 float）统一载入 XMM0
                # （int 经 cvtsi2sd），再存浮点栈槽
                self._load_numeric_to_xmm(aa[2], XMM0, fname)
                self._store_float(aa[0], XMM0, fname)
            else:
                self._load_operand(aa[2], T_R10, fname)
                self._store_to(aa[0], T_R10, fname)
        elif op == "BINOP":
            self._emit_binop(ins, fn)
        elif op == "UNOP":
            if aa[1] == "-" and self._operand_type(aa[2], fname) == T_FLOAT:
                # 浮点取负：movq 到 GPR，翻转符号位，movq 回 XMM
                self._load_float_operand(aa[2], XMM0, fname)
                a.movq_rr_xmm(T_RAX, XMM0)
                a.mov_imm64(T_RCX, 1 << 63)
                a.alu_rr("xor", T_RAX, T_RCX)
                a.movq_xmm_rr(XMM0, T_RAX)
                self._store_float(aa[0], XMM0, fname)
            else:
                self._load_operand(aa[2], T_R10, fname)
                if aa[1] == "not":
                    a.xor_rr(T_RAX, T_RAX)
                    a.test_rr(T_R10, T_R10)
                    a.setcc("je", T_RAX)
                    a.mov_rr(T_R10, T_RAX)
                elif aa[1] == "-":
                    a.neg(T_R10)
                self._store_to(aa[0], T_R10, fname)
        elif op == "JUMP":
            a.jmp("__lb_%s_%s" % (fname, aa[0]))
        elif op == "JUMP_IF_FALSE":
            self._load_operand(aa[0], REG["r10"], fname)
            a.test_rr(REG["r10"], REG["r10"])
            a.jcc("je", "__lb_%s_%s" % (fname, aa[1]))
        elif op == "CALL":
            if id(ins) in self.ffi_desc:
                self._emit_ffi_call(ins, fn)
            else:
                self._emit_call(ins, fn)
        elif op == "RETURN":
            if self._operand_type(aa[0], fname) == T_FLOAT:
                self._load_float_operand(aa[0], XMM0, fname)
            else:
                self._load_operand(aa[0], REG["rax"], fname)
            a.jmp("__ep_" + fname)
        elif op == "PRINT":
            self._emit_print(ins, fn)
        elif op == "LIST":
            self._emit_list(ins, fname)
        elif op == "DICT":
            self._emit_dict(ins, fname)
        elif op == "INDEX":
            self._emit_index(ins, fname)
        elif op == "SETINDEX":
            self._emit_setindex(ins, fname)
        elif op == "CALLMETHOD":
            self._emit_callmethod(ins, fname)
        elif op == "ITER":
            self._emit_iter(ins, fname)
        elif op == "ITER_NEXT":
            self._emit_iter_next(ins, fname)

    # ---------- 容器指令 ----------
    def _emit_list(self, ins, fname):
        a = self.asm
        dst, items = ins.args[0], ins.args[1:]
        n = len(items)
        a.mov_imm32(T_RCX, n)
        a.call("__rt_list_new")
        self._store_to(dst, T_RAX, fname)
        for i, item in enumerate(items):
            self._load_operand(dst, T_RCX, fname)
            a.mov_imm32(T_RDX, i)
            self._load_operand(item, T_R8, fname)
            a.call("__rt_list_set")

    def _emit_dict(self, ins, fname):
        a = self.asm
        dst = ins.args[0]
        flat = ins.args[1:]
        npair = len(flat) // 2
        a.mov_imm32(T_RCX, npair)
        a.call("__rt_dict_new")
        self._store_to(dst, T_RAX, fname)
        for j in range(npair):
            key = flat[2 * j]
            val = flat[2 * j + 1]
            self._load_operand(dst, T_RCX, fname)
            self._load_operand(key, T_RDX, fname)
            self._load_operand(val, T_R8, fname)
            a.call("__rt_dict_store")

    def _emit_index(self, ins, fname):
        a = self.asm
        dst, base, idx = ins.args
        btype = self._operand_type(base, fname)
        if btype == T_STR:
            self._load_operand(base, T_RCX, fname)
            self._load_operand(idx, T_RDX, fname)
            a.call("__rt_str_char")
            self._store_to(dst, T_RAX, fname)
            return
        self._load_operand(base, T_RCX, fname)
        self._load_operand(idx, T_RDX, fname)
        if btype == T_DICT:
            a.call("__rt_dict_get")
        else:
            a.call("__rt_list_get")
        self._store_to(dst, T_RAX, fname)

    def _emit_setindex(self, ins, fname):
        a = self.asm
        container, idx, val = ins.args
        ctype = self._operand_type(container, fname)
        self._load_operand(container, T_RCX, fname)
        self._load_operand(idx, T_RDX, fname)
        self._load_operand(val, T_R8, fname)
        if ctype == T_DICT:
            a.call("__rt_dict_store")
        else:
            a.call("__rt_list_store")

    def _emit_callmethod(self, ins, fname):
        a = self.asm
        dst, obj, method_lit, margs = (
            ins.args[0], ins.args[1], ins.args[2], ins.args[3:])
        method = method_lit.value
        if method == "append":
            self._load_operand(obj, T_RCX, fname)
            self._load_operand(margs[0], T_RDX, fname)
            a.call("__rt_list_append")
            self._store_to(dst, T_RAX, fname)
        else:
            raise ImporException(
                "BackendError",
                "原生后端暂不支持列表方法 %s（第 %s 行）；请改用 `impor run`"
                % (method, ins.lineno), ins.lineno)

    def _emit_iter(self, ins, fname):
        a = self.asm
        dst, src = ins.args
        self._load_operand(src, T_RCX, fname)
        a.call("__rt_iter_new")
        self._store_to(dst, T_RAX, fname)

    def _emit_iter_next(self, ins, fname):
        a = self.asm
        dst, it, endlabel = ins.args
        end_sym = "__lb_%s_%s" % (fname, endlabel)
        self._load_operand(it, T_R10, fname)
        a.load(T_R11, T_R10, ITER_LIST)          # list
        a.load(T_R9, T_R10, ITER_IDX)            # idx
        a.load(T_R8, T_R11, LIST_LEN)            # len
        a.alu_rr("cmp", T_R9, T_R8)
        a.jcc("jae", end_sym)                    # idx >= len -> 结束
        a.load(T_R8, T_R11, LIST_ELEMS)
        a.mov_rr(T_RCX, T_R9)
        a.shift_imm("shl", T_RCX, 3)
        a.load_idx(T_RAX, T_R8, T_RCX, 1, 0)     # elems[idx]
        self._store_to(dst, T_RAX, fname)
        a.alu_ri("add", T_R9, 1)
        a.store(T_R9, T_R10, ITER_IDX)           # idx += 1

    def _emit_binop(self, ins, fn):
        a = self.asm
        aa = ins.args
        dst, op = aa[0], aa[1]
        tl = self._operand_type(aa[2], fn.name)
        tr = self._operand_type(aa[3], fn.name)
        any_float = tl == T_FLOAT or tr == T_FLOAT
        # 运行时字符串拼接（str+str）：结果由 __rt_concat 在 GC 堆上分配。
        # 异构 dict 取出的值静态类型为 unknown，但运行时实际是 str：已知一侧
        # 确定为 str 时，另一侧 str/unknown 都按字符串拼接（str 不会与 int 相加）。
        if op == "+" and ((tl == T_STR and tr in (T_STR, T_UNKNOWN))
                          or (tr == T_STR and tl in (T_STR, T_UNKNOWN))):
            self._load_operand(aa[2], T_RCX, fn.name)
            self._load_operand(aa[3], T_RDX, fn.name)
            a.call("__rt_concat")
            self._store_to(dst, T_RAX, fn.name)
            return
        # 浮点算术。"/" 恒为浮点除法（int 操作数经 cvtsi2sd 转换），
        # 其余 +-* 仅在至少一个操作数为 float 时才走 SSE2 路径。
        if op in ("+", "-", "*", "/") and (any_float or op == "/"):
            self._load_numeric_to_xmm(aa[2], XMM0, fn.name)
            self._load_numeric_to_xmm(aa[3], XMM1, fn.name)
            if op == "+":
                a.addsd(XMM0, XMM1)
            elif op == "-":
                a.subsd(XMM0, XMM1)
            elif op == "*":
                a.mulsd(XMM0, XMM1)
            else:
                # 除零静默成 inf 是"安全区里藏未定义行为"：解释器在这里抛
                # ZeroDivisionError [E1001]，原生档必须同样中止，否则同一份源码
                # 在两档下结论相反（10/0 得到 inf 而不是报错）。
                # 先判 NaN（comisd 对无序会置 ZF=1），否则 NaN/0 会被误判成除零。
                a.xorpd(XMM5, XMM5)
                a.comisd(XMM1, XMM5)
                dz = self._next_mem_label()
                skip = "__dz_skip_%d" % dz
                a.jcc("jp", skip)
                a.jcc("jne", skip)
                a.call("__rt_divzero_trap")
                a.label(skip)
                a.divsd(XMM0, XMM1)
            self._store_float(dst, XMM0, fn.name)
            return
        # 浮点比较（结果 bool）
        if op in _CMP_CC and any_float:
            self._load_numeric_to_xmm(aa[2], XMM0, fn.name)
            self._load_numeric_to_xmm(aa[3], XMM1, fn.name)
            a.xor_rr(T_RAX, T_RAX)
            a.comisd(XMM0, XMM1)
            a.setcc(_FP_CMP_CC[op], T_RAX)
            a.mov_rr(T_R10, T_RAX)
            self._store_to(dst, T_R10, fn.name)
            return
        # 字符串相等/不等：内容比较（不能走整数指针比较，否则非驻留串恒判不等）。
        # 一侧确定 str、另一侧 str/unknown 即走内容比较（unknown 运行时为 str）。
        if op in ("==", "!=") and ((tl == T_STR and tr in (T_STR, T_UNKNOWN))
                                   or (tr == T_STR and tl in (T_STR, T_UNKNOWN))):
            self._load_operand(aa[2], T_RCX, fn.name)
            self._load_operand(aa[3], T_RDX, fn.name)
            a.call("__rt_str_eq")
            if op == "!=":
                # 内容相等 RAX=1，!= 需取反：RAX==0 时置 1
                a.test_rr(T_RAX, T_RAX)
                a.setcc("je", T_RAX)
            self._store_to(dst, T_RAX, fn.name)
            return
        # 字符串排序比较（< > <= >=）：字典序。__rt_str_cmp 返回 -1/0/1，再与 0 做有符号比较。
        # 一侧确定 str、另一侧 str/unknown 即走字典序（unknown 运行时为 str）。
        if op in ("<", ">", "<=", ">=") and ((tl == T_STR and tr in (T_STR, T_UNKNOWN))
                                             or (tr == T_STR and tl in (T_STR, T_UNKNOWN))):
            self._load_operand(aa[2], T_RCX, fn.name)
            self._load_operand(aa[3], T_RDX, fn.name)
            a.call("__rt_str_cmp")
            a.xor_rr(T_R10, T_R10)
            a.alu_rr("cmp", T_RAX, T_R10)
            a.setcc(_CMP_CC[op], T_R10)
            self._store_to(dst, T_R10, fn.name)
            return
        # 整数路径
        # 两侧均 unknown 的相等/不等：运行时动态分派（可能是字符串，也可能是 int），
        # 不能直接做整数指针比较，否则非驻留字符串恒判不等。
        if op in ("==", "!=") and tl == T_UNKNOWN and tr == T_UNKNOWN:
            if self.freestanding:
                # 裸机档没有运行时：__rt_eq_dyn 是链接期才发现的未定义符号，
                # 报出来只剩一句"链接器找不到 __rt_eq_dyn"，跟源码位置毫无关系。
                # 在这里当场拦住，并把两个操作数点名——它们就是线索。
                raise ImporException(
                    "BackendError",
                    "裸机档无法比较两个类型未知的值（%s %s %s）："
                    "原生后端会调用 __rt_eq_dyn 做运行时分派，而裸机档没有运行时。"
                    "把两侧都变成确定的整数（比如先 `var x = 0` 再赋值），"
                    "或改用原生后端认识的内建（peek64/inb/os_* 现在都会推断成 int）。"
                    % (_describe_operand(aa[2]), op, _describe_operand(aa[3])), 0)
            self._load_operand(aa[2], T_RCX, fn.name)
            self._load_operand(aa[3], T_RDX, fn.name)
            a.call("__rt_eq_dyn")
            if op == "!=":
                a.test_rr(T_RAX, T_RAX)
                a.setcc("je", T_RAX)
            self._store_to(dst, T_RAX, fn.name)
            return
        self._load_operand(aa[2], T_R10, fn.name)
        self._load_operand(aa[3], T_R11, fn.name)
        if op in ("+", "-"):
            a.alu_rr("add" if op == "+" else "sub", T_R10, T_R11)
            # 溢出必须中止：解释器在这里抛 E1012，原生档若静默环绕，
            # 同一份源码会给出两个不同的数（且没有任何痕迹）。
            # 裸机档不打印消息（没有运行时文案），所以不引 RCX，省下符号依赖。
            if not self.freestanding:
                a.lea_rip(T_RCX, M_OVF_ADD if op == "+" else M_OVF_SUB)
            a.jcc("jo", "__rt_ovf_trap")
        elif op == "*":
            a.imul_rr(T_R10, T_R11)
            if not self.freestanding:
                a.lea_rip(T_RCX, M_OVF_MUL)
            a.jcc("jo", "__rt_ovf_trap")
        elif op in ("//", "%"):
            a.test_rr(T_R11, T_R11)
            a.jcc("je", "__rt_divzero_trap")
            a.mov_rr(T_RAX, T_R10)
            a.cqo()
            a.idiv(T_R11)
            if op == "%":
                # idiv 给截断余数；Impor 为 floor 取模：余数非零且异号时
                # 余数 += 除数（与 div 内建的 floor 商配套）
                n = self._b_n
                self._b_n += 1
                ok = "__mod_ok_%d" % n
                a.test_rr(T_RDX, T_RDX)
                a.jcc("je", ok)
                a.mov_rr(T_R8, T_R10)
                a.alu_rr("xor", T_R8, T_R11)
                a.jcc("jns", ok)
                a.alu_rr("add", T_RDX, T_R11)
                a.label(ok)
                a.mov_rr(T_R10, T_RDX)
            else:
                a.mov_rr(T_R10, T_RAX)
        elif op in _CMP_CC:
            a.xor_rr(T_RAX, T_RAX)
            a.alu_rr("cmp", T_R10, T_R11)
            a.setcc(_CMP_CC[op], T_RAX)
            a.mov_rr(T_R10, T_RAX)
        self._store_to(dst, T_R10, fn.name)

    def _emit_call(self, ins, fn):
        a = self.asm
        aa = ins.args
        dst, callee = aa[0], aa[1]
        if callee in NATIVE_BUILTINS:
            self._emit_builtin_call(ins, fn)
            return
        argvals = aa[2:]
        arg_regs = [REG["rcx"], REG["rdx"], REG["r8"], REG["r9"]]
        for i, x in enumerate(argvals):
            is_fp = self._operand_type(x, fn.name) == T_FLOAT
            if is_fp:
                if i < 4:
                    # 浮点实参载入 XMM(i)
                    self._load_float_operand(x, i, fn.name)
                else:
                    # 第5+ 浮点参数：用 XMM5 临时（勿碰承载参数的 XMM0-3），
                    # 取 bits 存入栈参数槽
                    self._load_float_operand(x, XMM5, fn.name)
                    a.movq_rr_xmm(T_R10, XMM5)
                    a.store(T_R10, REG["rsp"], 32 + 8 * (i - 4))
            else:
                self._load_operand(x, REG["r10"], fn.name)
                if i < 4:
                    a.mov_rr(arg_regs[i], REG["r10"])
                else:
                    a.store(REG["r10"], REG["rsp"], 32 + 8 * (i - 4))
        a.call(self._fn_label(callee))
        # 浮点返回值在 XMM0（家=浮点栈槽），整数返回值在 RAX（家=整数 alloc）
        if self.ret.get(callee) == T_FLOAT:
            self._store_float(dst, XMM0, fn.name)
        else:
            self._store_to(dst, REG["rax"], fn.name)

    # ---------- 内建调用（len/int/str/ord/chr，均单参数） ----------
    def _emit_sys_call(self, nr, operands, dst, fn, lineno=0):
        """发一次 Linux 系统调用，参数 0~6 个，返回值存进 dst。

        参数顺序照内核约定：RDI/RSI/RDX/R10/R8/R9。RDI 在 REAL_REGS 里，
        是会被寄存器分配器真正分出去的；RSI/RDX/R8/R9 也随时可能承载活值。
        所以调用前后各保存/恢复一次，不能让 syscall 的参数写法污染调用方状态——
        这种污染在测试里表现为"某个变量莫名变了个数"，极难定位。
        R10/R11 是 scratch，不进保存列表；装载实参一律走 R11，避免和第四实参撞车。
        """
        a = self.asm
        arg_regs = ("rdi", "rsi", "rdx", "r10", "r8", "r9")
        saved = ("rdi", "rsi", "rdx", "r8", "r9")
        for r in saved:
            a.push(REG[r])
        # 逐个求值后压栈，避免先算的实参被后算的求值过程改掉
        for op in reversed(operands):
            self._load_operand(op, REG["r11"], fn.name)
            a.push(REG["r11"])
        for r in arg_regs[:len(operands)]:
            a.pop(REG[r])
        a.mov_imm32(REG["rax"], nr)
        a.syscall()
        a.mov_rr(REG["r11"], REG["rax"])       # 先接住返回值，再恢复寄存器
        for r in reversed(saved):
            a.pop(REG[r])
        a.mov_rr(REG["rax"], REG["r11"])
        self._store_to(dst, REG["rax"], fn.name)

    def _emit_builtin_call(self, ins, fn):
        a = self.asm
        aa = ins.args
        dst, callee = aa[0], aa[1]
        if callee == "to_str":
            # to_str 语义等同 str，归一化后复用函数末尾完整的 str 发射（全类型）
            callee = "str"
        if callee == "exit":
            # exit(code)：win=ExitProcess；linux=exit_group 系统调用（零导入）
            code_op = aa[2] if len(aa) > 2 else Lit(0)
            self._load_operand(code_op, T_RCX, fn.name)
            if self.target == "linux":
                from . import linux_rt
                a.mov_rr(REG["rdi"], REG["rcx"])
                a.mov_imm32(REG["rax"], linux_rt.SYS_EXIT_GROUP)  # 231
                a.syscall()
            else:
                a.call_rip("ExitProcess")
            return
        # ---------------------------------------------------------------
        # 5.18.0（系统语言 S1）：内存模型
        #
        # 四个入口，全部是编译期或单条指令级操作，不引入任何库：
        #   sizeof("T")          编译期常量：类型/struct 的字节大小
        #   offsetof("T", "f")   编译期常量：字段字节偏移（布局 = 8 字节一槽）
        #   alloc(n)             目标平台页分配（win=VirtualAlloc，linux=anon mmap）
        #   peek8/16/32/64(a)    按宽度读地址，零扩展
        #   poke8/16/32/64(a, v) 按宽度写地址，取低位置
        #   memzero(a, n)        rep stosb 清零
        #   memcpy(d, s, n)      rep movsb 拷贝
        #
        # 这是"地址从只能写变成可读"的那一步：此前 std/mem 只能 put 不能 get，
        # 系统程序连一个链表都走不动。
        # ---------------------------------------------------------------
        if callee == "sizeof":
            size = self._type_size_of(aa[2] if len(aa) > 2 else None)
            if size is None:
                raise ImporException(
                    "BackendError",
                    "sizeof 的参数必须是类型名或 struct 名的字符串，"
                    "例如 sizeof(\"u64\") / sizeof(\"Point\")",
                    ins.lineno)
            a.mov_imm64(REG["rax"], size)
            self._store_to(dst, REG["rax"], fn.name)
            return
        if callee == "offsetof":
            cls_name = _const_str(aa[2] if len(aa) > 2 else None)
            fld = _const_str(aa[3] if len(aa) > 3 else None)
            cls = self.module.class_by_name(cls_name) if cls_name else None
            off = cls.field_offset(fld) if (cls is not None and cls.is_struct) else None
            if off is None:
                raise ImporException(
                    "BackendError",
                    "offsetof(\"%s\", \"%s\")：没有这个 struct 或字段"
                    % (cls_name, fld),
                    ins.lineno)
            a.mov_imm64(REG["rax"], off)
            self._store_to(dst, REG["rax"], fn.name)
            return
        if callee == "elem":
            # elem(base, i, "T") = base + i * sizeof("T")
            # 存在的意义：把"第 i 块从哪开始"这件事交给编译器算。手写 i * stride
            # 一旦 stride 记错（改了 struct 字段数就会变），写入会静默落到隔壁块里，
            # 这是 A 档口径下最容易犯且最难查的错。
            size = self._type_size_of(aa[4] if len(aa) > 4 else None)
            if size is None:
                raise ImporException(
                    "BackendError",
                    "elem 的第三个参数必须是 struct 名的字符串，例如"
                    " elem(arena, i, \"Point\")",
                    ins.lineno)
            self._load_operand(aa[2], REG["r10"], fn.name)
            self._load_operand(aa[3], REG["r11"], fn.name)
            a.mov_imm64(REG["rax"], size)
            a.imul_rr(REG["r11"], REG["rax"])
            a.alu_rr("add", REG["r10"], REG["r11"])
            self._store_to(dst, REG["r10"], fn.name)
            return
        if callee == "alloc":
            self._load_operand(aa[2], REG["r10"], fn.name)
            if self.target == "linux":
                from . import linux_rt
                # 与 os_* 同法：mmap 要动 RDI/RSI/RDX/R8/R9，先保存再发
                saved = ("rdi", "rsi", "rdx", "r8", "r9")
                for r in saved:
                    a.push(REG[r])
                linux_rt.emit_anon_mmap(a, REG["r10"], 3)   # PROT_READ|PROT_WRITE
                a.mov_rr(REG["r10"], REG["rax"])
                for r in reversed(saved):
                    a.pop(REG[r])
                a.mov_rr(REG["rax"], REG["r10"])
            else:
                a.mov_rr(REG["rdx"], REG["r10"])
                a.xor_rr(REG["rcx"], REG["rcx"])
                a.mov_imm32(REG["r8"], MEM_COMMIT_RESERVE)
                a.mov_imm32(REG["r9"], PAGE_READWRITE)
                a.sub_rsp(32)
                a.call_rip("VirtualAlloc")
                a.add_rsp(32)
            self._store_to(dst, REG["rax"], fn.name)
            return
        if callee in _STAT_FIELDS:
            # struct stat 是内核结构，字段偏移不该散落在用户代码里——
            # 和 elem 一个道理：让编译器持有"布局知识"，用户只写语义。
            self._load_operand(aa[2], REG["r10"], fn.name)
            a.mov_imm32(REG["rax"], _STAT_FIELDS[callee][1])
            a.alu_rr("add", REG["r10"], REG["rax"])
            if _STAT_FIELDS[callee][0] == 4:
                a.load_dword(REG["rax"], REG["r10"], 0)
            else:
                a.load(REG["rax"], REG["r10"], 0)
            self._store_to(dst, REG["rax"], fn.name)
            return
        if callee == "os_mmap_shared":
            # 共享映射：写进去会回文件。MAP_SHARED=1，而不是私有那份 2。
            # 语义不同就是不同的内建，不做开关参数——开关会让人写出"我以为
            # 是私有其实在改文件"的代码。
            if self.target != "linux":
                raise ImporException(
                    "BackendError",
                    "os_mmap_shared() 是 Linux 系统调用；Windows 目标请用 ffi_call",
                    ins.lineno)
            from . import linux_rt
            fd = aa[2] if len(aa) > 2 else Lit(0)
            ln = aa[3] if len(aa) > 3 else Lit(0)
            off = aa[4] if len(aa) > 4 else Lit(0)
            self._emit_sys_call(linux_rt.SYS_MMAP,
                                [Lit(0), ln, Lit(3), Lit(1), fd, off],
                                dst, fn, ins.lineno)
            return
        if callee in ("os_argc", "os_argv"):
            a.lea_rip(REG["r10"], OS_ARGS_SYM)
            if callee == "os_argc":
                a.load(REG["rax"], REG["r10"], 0)
            else:
                self._load_operand(aa[2] if len(aa) > 2 else Lit(0),
                                   REG["r11"], fn.name)
                a.mov_imm32(REG["rax"], 8)
                a.imul_rr(REG["r11"], REG["rax"])
                a.load(REG["rax"], REG["r10"], 8)        # argv 基址
                a.alu_rr("add", REG["r11"], REG["rax"])
                a.load(REG["rax"], REG["r11"], 0)        # argv[i]
            self._store_to(dst, REG["rax"], fn.name)
            return
        if callee == "os_strlen":
            # 裸指针版 strlen：给 argv 这种"只有地址、没有类型"的字符串用
            self._load_operand(aa[2] if len(aa) > 2 else Lit(0), T_RCX, fn.name)
            a.call("__rt_strlen")
            self._store_to(dst, REG["rax"], fn.name)
            return
        if callee == "os_mmap_file":
            # mmap(addr=0, len, PROT_READ|WRITE=3, MAP_PRIVATE=2, fd, offset)
            # 只做私有只读映射的常见形态；offset 必须页对齐（通常传 0）。
            if self.target != "linux":
                raise ImporException(
                    "BackendError",
                    "os_mmap_file() 是 Linux 系统调用；Windows 目标请用 ffi_call",
                    ins.lineno)
            from . import linux_rt
            ln = aa[3] if len(aa) > 3 else Lit(0)
            fd = aa[2] if len(aa) > 2 else Lit(0)
            off = aa[4] if len(aa) > 4 else Lit(0)
            self._emit_sys_call(linux_rt.SYS_MMAP,
                                [Lit(0), ln, Lit(3), Lit(2), fd, off],
                                dst, fn, ins.lineno)
            return
        if callee in ("lidt", "cpu_cr2", "isr_addr", "sti"):
            # 5.22.0（S6 第二刀）：中断与缺页。
            if callee == "lidt":
                # 地址可以是变量（IDTR 往往先 poke 再装），装进 rax 后用 [rax] 形式。
                self._load_operand(aa[2], REG["rax"], fn.name)
                a.lidt_reg(REG["rax"])
            elif callee == "cpu_cr2":
                a.read_cr2(REG["rax"])
            elif callee == "sti":
                a.sti()
            else:
                vec = _as_int_literal(aa[2])
                if vec is None:
                    raise ImporException("BackendError", "isr_addr() 的向量号必须是常量", 0)
                lab = "_isr_%d" % vec
                if lab not in a.labels:
                    raise ImporException(
                        "BackendError",
                        "向量 %d 没有安装入口（内核只发了 8/13/14/32 的桩）" % vec, 0)
                base0 = self.base if self.base is not None else 0x100000
                a.mov_imm64(REG["rax"], base0 + 0x1000 + a.labels[lab])
            self._store_to(dst, REG["rax"], fn.name)
            return
        if callee in ("lgdt", "ltr", "enter_user"):
            # 5.24.0（S6 第四刀）：GDT / TSS / 降权。
            from . import kern_rt as _kr
            if callee == "lgdt":
                # 和 lidt 同形：伪描述符地址可以是变量，先装进 rax 再用 [rax]。
                self._load_operand(aa[2], REG["rax"], fn.name)
                a.lgdt_reg(REG["rax"])
            elif callee == "ltr":
                self._load_operand(aa[2], REG["rax"], fn.name)
                a.ltr_reg(REG["rax"])
            else:
                # enter_user(rip, rsp)：铺一个 iretq 帧然后跳下去。
                # iretq 发现目标 cs 的 RPL 比当前低，就会去 TSS.rsp0 取内核栈——
                # 也就是"降权"这件事唯一的合法入口，没有任何别的指令能做。
                self._load_operand(aa[2], REG["r11"], fn.name)
                self._load_operand(aa[3], REG["r10"], fn.name)
                a.push_imm8(_kr.SEL_UDATA)
                a.push(REG["r10"])
                a.push_imm32(0x202)                 # RFLAGS：IF=1，IF 不清就再也进不来中断
                a.push_imm8(_kr.SEL_UCODE)
                a.push(REG["r11"])
                a.iretq()
                self._store_to(dst, REG["rax"], fn.name)
            return
        if callee == "syscall_enable":
            # 5.30.0（S7）：把 SYSCALL 这条"免过门"的入口接上。三件事：
            # EFER.SCE 打开、STAR 定段、LSTAR 定入口，最后 FMASK 定进门时的标志屏蔽。
            # 一个都不能少：SCE 不开 → 用户进程执行 0F 05 直接 #UD；
            # STAR 低半没写 → SYSCALL 装的 CS 是 0，第一条指令就 #GP。
            from . import kern_rt as _kr
            if "_syscall_entry" not in a.labels:
                raise ImporException(
                    "BackendError",
                    "syscall_enable() 需要内核入口桩（模块里要有 k_irq）", 0)
            base0 = self.base if self.base is not None else 0x100000
            entry = base0 + 0x1000 + a.labels["_syscall_entry"]
            # rax/rcx/rdx 是易失寄存器，但这段机器码对上游的分配器不透明，存一下最省心
            a.push(REG["rax"])
            a.push(REG["rcx"])
            a.push(REG["rdx"])
            # EFER 只能读-改-写：直接写常数会顺手清掉 NXE/LME 之类的位，当场崩
            a.raw(b"\xB9" + struct.pack("<I", _kr.MSR_EFER))
            a.raw(b"\x0F\x32")                                  # rdmsr
            a.raw(b"\x0D" + struct.pack("<I", _kr.EFER_SCE))    # or eax, 1
            a.raw(b"\x0F\x30")                                  # wrmsr
            for msr, val in ((_kr.MSR_STAR, _kr.STAR_VALUE),
                             (_kr.MSR_LSTAR, entry),
                             (_kr.MSR_FMASK, _kr.FMASK_VALUE)):
                a.raw(b"\xB9" + struct.pack("<I", msr))    # mov ecx, msr
                a.raw(b"\xB8" + struct.pack("<I", val & 0xFFFFFFFF))          # mov eax, lo
                a.raw(b"\xBA" + struct.pack("<I", (val >> 32) & 0xFFFFFFFF))  # mov edx, hi
                a.raw(b"\x0F\x30")                          # wrmsr
            a.pop(REG["rdx"])
            a.pop(REG["rcx"])
            a.pop(REG["rax"])
            a.mov_imm64(REG["rax"], entry)      # 返回值 = 入口地址，方便断言/打印
            self._store_to(dst, REG["rax"], fn.name)
            return
        if callee == "ctx_switch":
            # 5.21.0（S6）：任务切换。save_addr 是"把当前栈指针存到哪"，
            # new_sp 是"另一条执行流上次停下的栈指针"。两个参数都是地址/数值，
            # 走 r10/r11 传，避免占用可分配寄存器 rdi。
            # 必须是 call 一个真子程序，不能内联：ctx_switch 靠"保存的 rsp + ret"
            # 跳回另一条流，内联时栈上没有返回地址，ret 会弹到调用者的局部变量上。
            self._load_operand(aa[2], REG["r10"], fn.name)
            self._load_operand(aa[3], REG["r11"], fn.name)
            a.call("__ctx_switch")
            self._store_to(dst, REG["rax"], fn.name)
            return
        if callee == "tlb_flush":
            # 改完页表必须让 TLB 丢掉旧表项。整机刷新就重载 CR3。
            a.read_cr3(REG["rax"])
            a.write_cr3(REG["rax"])
            self._store_to(dst, REG["rax"], fn.name)
            return
        if callee in ("cpu_cr0", "cpu_wp_on"):
            # 5.33.0（S7）：CR0.WP。x86 的默认值是 0——ring0 写只读页**不报错**，
            # 所以"页表里 W=0"只是给用户态看的一句话，内核自己犯错时它装作没看见。
            # 置上 WP（bit16）之后，写只读页这条错对 CPL0 也成立：
            # 内核里任何一个野指针、任何一次"忘了先 mprotect 就拷段"，都当场 #PF。
            a.read_cr0(REG["rax"])
            if callee == "cpu_wp_on":
                a.alu_ri("or", REG["rax"], 0x10000)
                a.write_cr0(REG["rax"])
            self._store_to(dst, REG["rax"], fn.name)
            return
        if callee in ("outb", "inb", "cpu_cs", "cpu_cr3"):
            # 5.21.0（S6）：内核档的 I/O 与自证。
            # out/in 是特权指令：CPL>0 时执行立刻 #GP，进程会被内核杀掉。
            # 所以"能往串口写一个字节"这件事，本身就是"我在 ring0"的证据。
            # cpu_cr3 读的是硬件里真正生效的页表基址——如果它等于我们自己铺的
            # 0x60000，就说明分页用的是我们的表，不是固件留下的表。
            if callee == "outb":
                self._load_operand(aa[2], REG["rdx"], fn.name)
                self._load_operand(aa[3], REG["rax"], fn.name)
                a.out_dx_al()
            elif callee == "inb":
                self._load_operand(aa[2], REG["rdx"], fn.name)
                a.in_al_dx()
                a.movzx8(REG["rax"], REG["rax"])
            elif callee == "cpu_cs":
                a.read_cs(REG["rax"])
            else:
                a.read_cr3(REG["rax"])
            self._store_to(dst, REG["rax"], fn.name)
            return
        if callee == "os_map_at":
            # 5.20.0（S5 加载器）：唯一一个把 addr/prot/flags 完全交给调用方的映射。
            # 前面三个 mmap 内建都替调用方定了参数，加载器恰恰不能接受这种"体贴"：
            # 它必须按子程序自己的 p_vaddr / p_flags 铺段。fd=-1 只对匿名映射合法。
            if self.target != "linux":
                raise ImporException(
                    "BackendError",
                    "os_map_at() 是 Linux 系统调用；Windows 目标请用 ffi_call",
                    ins.lineno)
            from . import linux_rt
            self._emit_sys_call(
                linux_rt.SYS_MMAP,
                [aa[2], aa[3], aa[4], aa[5], Lit(-1), Lit(0)],
                dst, fn, ins.lineno)
            return
        if callee == "os_mprotect":
            # 加载器先把段铺成可写（不写就拷不进去），拷完再收回成真正的权限。
            # 少了这一步，R+X 的段在拷贝阶段就会被内核拒掉。
            if self.target != "linux":
                raise ImporException(
                    "BackendError",
                    "os_mprotect() 是 Linux 系统调用；Windows 目标请用 ffi_call",
                    ins.lineno)
            from . import linux_rt
            self._emit_sys_call(
                linux_rt.SYS_MPROTECT,
                [aa[2], aa[3], aa[4]], dst, fn, ins.lineno)
            return
        if callee == "os_jump":
            # os_jump(entry, sp)：换栈、跳过去，**不返回**。
            # 这是全语言唯一一处控制流离开当前映像的地方：entry 是别的程序的
            # 入口地址，编译期不存在，所以只能 jmp r/m64（x64asm.jmp_reg）。
            # 之后本函数帧不再有意义，因此不做 _store_to。
            self._load_operand(aa[2], REG["r10"], fn.name)
            self._load_operand(aa[3], REG["r11"], fn.name)
            a.mov_rr(REG["rsp"], REG["r11"])
            a.jmp_reg(REG["r10"])
            return
        if callee in _OS_CALLS:
            # 5.19.0（S4 std.os）：四个最基础的系统调用。
            # 参数个数与顺序直接对应内核约定，不做包装、不做缓冲——
            # 这一层要能被当作"操作系统接口"看，就不能自己发明语义。
            #   os_open(path, flags, mode) -> fd（失败为负数）
            #   os_read(fd, buf, len)      -> 读到的字节数（0=EOF，负=错误）
            #   os_write(fd, buf, len)     -> 写入的字节数
            #   os_close(fd)               -> 0 或负错误码
            if self.target != "linux":
                raise ImporException(
                    "BackendError",
                    "%s() 是 Linux 系统调用；Windows 目标请用 ffi_call"
                    % callee, ins.lineno)
            from . import linux_rt
            nr = _OS_CALLS[callee]
            nargs = _OS_ARITY[callee]
            args = [aa[2 + i] if len(aa) > 2 + i else Lit(0)
                    for i in range(nargs)]
            self._emit_sys_call(nr, args, dst, fn, ins.lineno)
            return
        if callee in _PEEK_WIDTHS:
            self._load_operand(aa[2], REG["r10"], fn.name)
            w = _PEEK_WIDTHS[callee]
            if w == 1:
                a.load_byte(REG["rax"], REG["r10"], 0)
            elif w == 2:
                a.load_word16(REG["rax"], REG["r10"], 0)
            elif w == 4:
                a.load_dword(REG["rax"], REG["r10"], 0)
            else:
                a.load(REG["rax"], REG["r10"], 0)
            self._store_to(dst, REG["rax"], fn.name)
            return
        if callee in _POKE_WIDTHS:
            self._load_operand(aa[2], REG["r10"], fn.name)
            self._load_operand(aa[3], REG["r11"], fn.name)
            w = _POKE_WIDTHS[callee]
            if w == 1:
                a.store_byte(REG["r11"], REG["r10"], 0)
            elif w == 2:
                a.store_word16(REG["r11"], REG["r10"], 0)
            elif w == 4:
                a.store_dword(REG["r11"], REG["r10"], 0)
            else:
                a.store(REG["r11"], REG["r10"], 0)
            a.mov_imm32(REG["rax"], 0)
            self._store_to(dst, REG["rax"], fn.name)
            return
        if callee == "memzero":
            # 只用 scratch（R10/R11/RAX），不碰 RDI：RDI 在 REAL_REGS 里，可能承载活变量
            self._load_operand(aa[2], REG["r10"], fn.name)
            self._load_operand(aa[3], REG["r11"], fn.name)
            n = self._next_mem_label()
            lp, dn = "__memz_l%d" % n, "__memz_d%d" % n
            a.mov_imm32(REG["rax"], 0)
            a.label(lp)
            a.test_rr(REG["r11"], REG["r11"])
            a.jcc("je", dn)
            a.store_byte(REG["rax"], REG["r10"], 0)
            a.alu_ri("add", REG["r10"], 1)
            a.alu_ri("sub", REG["r11"], 1)
            a.jmp(lp)
            a.label(dn)
            self._store_to(dst, REG["rax"], fn.name)
            return
        if callee == "memcpy":
            self._load_operand(aa[2], REG["r10"], fn.name)
            self._load_operand(aa[3], REG["r11"], fn.name)
            self._load_operand(aa[4], REG["rdx"], fn.name)
            n = self._next_mem_label()
            lp, dn = "__memc_l%d" % n, "__memc_d%d" % n
            a.label(lp)
            a.test_rr(REG["rdx"], REG["rdx"])
            a.jcc("je", dn)
            a.load_byte(REG["rax"], REG["r11"], 0)
            a.store_byte(REG["rax"], REG["r10"], 0)
            a.alu_ri("add", REG["r10"], 1)
            a.alu_ri("add", REG["r11"], 1)
            a.alu_ri("sub", REG["rdx"], 1)
            a.jmp(lp)
            a.label(dn)
            a.mov_imm32(REG["rax"], 0)
            self._store_to(dst, REG["rax"], fn.name)
            return
        if callee == "to_num":
            # to_num(s)：入参为字符串。复用 __rt_int_str——其内部经 __rt_atod
            # 完整解析（自动 strip、符号、小数、指数），失败/溢出统一归零，返回整数。
            self._load_operand(aa[2], T_RCX, fn.name)
            a.call("__rt_int_str")
            self._store_to(dst, T_RAX, fn.name)
            return
        if callee == "str_eq":
            # str_eq(a, b)：RCX=a RDX=b，逐字节比较，RAX=0/1
            self._load_operand(aa[2], T_RCX, fn.name)
            self._load_operand(aa[3], T_RDX, fn.name)
            a.call("__rt_str_eq")
            self._store_to(dst, T_RAX, fn.name)
            return
        if callee == "strcut":
            # strcut(s, st, ed)：独立 runtime 例程 __rt_strcut，RCX=s RDX=st R8=ed，
            # 返回 RAX=托管串；例程自己保存非易失寄存器。shadow 由函数 call_area 预留。
            self._load_operand(aa[2], T_RCX, fn.name)
            self._load_operand(aa[3], T_RDX, fn.name)
            self._load_operand(aa[4], T_R8, fn.name)
            a.call("__rt_strcut")
            self._store_to(dst, T_RAX, fn.name)
            return
        if callee == "fileexists":
            # GetFileAttributesW(wpath)：返回 -1(0xFFFFFFFF) 即不存在
            idx = fn.body.index(ins)
            wj = self.sys_wbuf_map[(fn.name, idx)]
            wd = self._sys_wbuf_disp(wj, fn)
            self._sys_to_wide(aa[2], wd, fn)
            frame = self._sys_call_enter(0)
            a.lea_mem(T_RCX, self.rbp, wd)
            a.call_rip("GetFileAttributesW")
            n = self._b_n
            self._b_n += 1
            a.mov_imm32(T_RDX, 0xFFFFFFFF)
            a.alu_rr("cmp", T_RAX, T_RDX)
            a.jcc("je", "__fex_%d" % n)
            a.mov_imm32(T_RAX, 1)
            a.jmp("__fexm_%d" % n)
            a.label("__fex_%d" % n)
            a.xor_rr(T_RAX, T_RAX)
            a.label("__fexm_%d" % n)
            self._store_to(dst, T_RAX, fn.name)
            self._sys_call_leave(frame)
            return
        if callee == "filemv":
            # MoveFileW(wold, wnew)：非 0 成功
            idx = fn.body.index(ins)
            wj = self.sys_wbuf_map[(fn.name, idx)]
            wd0 = self._sys_wbuf_disp(wj, fn)
            wd1 = self._sys_wbuf_disp(wj + 1, fn)
            self._sys_to_wide(aa[2], wd0, fn)
            self._sys_to_wide(aa[3], wd1, fn)
            frame = self._sys_call_enter(0)
            a.lea_mem(T_RCX, self.rbp, wd0)
            a.lea_mem(T_RDX, self.rbp, wd1)
            a.call_rip("MoveFileW")
            n = self._b_n
            self._b_n += 1
            a.test_rr(T_RAX, T_RAX)
            a.jcc("je", "__fmv_%d" % n)
            a.mov_imm32(T_RAX, 1)
            a.jmp("__fmvm_%d" % n)
            a.label("__fmv_%d" % n)
            a.xor_rr(T_RAX, T_RAX)
            a.label("__fmvm_%d" % n)
            self._store_to(dst, T_RAX, fn.name)
            self._sys_call_leave(frame)
            return
        if callee == "exedir":
            # GetModuleFileNameW 取模块路径，截到最后一个反斜杠，转回 UTF-8
            idx = fn.body.index(ins)
            wj = self.sys_wbuf_map[(fn.name, idx)]
            wd0 = self._sys_wbuf_disp(wj, fn)
            wd1 = self._sys_wbuf_disp(wj + 1, fn)
            frame = self._sys_call_enter(0)
            a.xor_rr(T_RCX, T_RCX)
            a.lea_mem(T_RDX, self.rbp, wd0)
            a.mov_imm32(T_R8, 260)
            a.call_rip("GetModuleFileNameW")
            self._sys_call_leave(frame)
            # 找最后一个反斜杠（UTF-16 0x5C）：last 存 tmp0，遍历指针 p 存 tmp1
            t0 = self._sys_tmp_disp(0, fn)
            t1 = self._sys_tmp_disp(1, fn)
            a.xor_rr(T_RAX, T_RAX)
            a.store(T_RAX, self.rbp, t0)
            a.lea_mem(T_RAX, self.rbp, wd0)
            a.store(T_RAX, self.rbp, t1)
            n0 = self._b_n
            self._b_n += 1
            a.label("__ex_lp_%d" % n0)
            a.load(T_RAX, self.rbp, t1)
            a.load_word16(T_RCX, T_RAX, 0)
            a.test_rr(T_RCX, T_RCX)
            a.jcc("je", "__ex_dn_%d" % n0)
            n1 = self._b_n
            self._b_n += 1
            a.mov_imm32(T_RDX, 0x5C)
            a.alu_rr("cmp", T_RCX, T_RDX)
            a.jcc("jne", "__ex_nx_%d" % n1)
            a.load(T_RAX, self.rbp, t1)
            a.store(T_RAX, self.rbp, t0)
            a.label("__ex_nx_%d" % n1)
            a.load(T_RAX, self.rbp, t1)
            a.alu_ri("add", T_RAX, 2)
            a.store(T_RAX, self.rbp, t1)
            a.jmp("__ex_lp_%d" % n0)
            a.label("__ex_dn_%d" % n0)
            # 在 last 处写 16 位 NUL 截断（last 为 0 则跳过）
            a.load(T_RAX, self.rbp, t0)
            n2 = self._b_n
            self._b_n += 1
            a.test_rr(T_RAX, T_RAX)
            a.jcc("je", "__ex_sk_%d" % n2)
            a.xor_rr(T_RCX, T_RCX)
            a.store_word16(T_RCX, T_RAX, 0)
            a.label("__ex_sk_%d" % n2)
            # WideCharToMultiByte(UTF8, 0, wdir, -1, out, 520, NULL, NULL)
            frame2 = self._sys_call_enter(4)
            a.mov_imm32(T_RCX, 65001)
            a.xor_rr(T_RDX, T_RDX)
            a.lea_mem(T_R8, self.rbp, wd0)
            a.mov_imm64(T_R9, 0xFFFFFFFFFFFFFFFF)
            a.lea_mem(T_R10, self.rbp, wd1)
            a.store(T_R10, REG["rsp"], 32)
            a.mov_imm32(T_R10, SYS_WBUF_BYTES)
            a.store(T_R10, REG["rsp"], 40)
            a.xor_rr(T_R10, T_R10)
            a.store(T_R10, REG["rsp"], 48)
            a.store(T_R10, REG["rsp"], 56)
            a.call_rip("WideCharToMultiByte")
            self._sys_call_leave(frame2)
            a.lea_mem(T_RCX, self.rbp, wd1)
            a.call("__rt_str_new")
            self._store_to(dst, T_RAX, fn.name)
            return
        if callee == "args":
            # GetCommandLineW + CommandLineToArgvW 解析，逐个转 UTF-8 托管串并 append
            idx = fn.body.index(ins)
            wj = self.sys_wbuf_map[(fn.name, idx)]
            wd0 = self._sys_wbuf_disp(wj, fn)
            t0 = self._sys_tmp_disp(0, fn)   # argc
            t1 = self._sys_tmp_disp(1, fn)   # argv 数组
            t2 = self._sys_tmp_disp(2, fn)   # list
            t3 = self._sys_tmp_disp(3, fn)   # i
            t4 = self._sys_tmp_disp(4, fn)   # 当前宽参数
            # 5.10.0 先清零 argc 槽：CommandLineToArgvW 只写 32 位 int，
            # 高 4 字节若残留栈垃圾，会让下方 64 位循环边界比较失效，越界读 argv 崩溃
            a.xor_rr(T_RAX, T_RAX)
            a.store(T_RAX, self.rbp, t0)
            frame = self._sys_call_enter(0)
            a.call_rip("GetCommandLineW")
            a.mov_rr(T_RCX, T_RAX)
            a.lea_mem(T_RDX, self.rbp, t0)
            a.call_rip("CommandLineToArgvW")
            a.store(T_RAX, self.rbp, t1)
            self._sys_call_leave(frame)
            # 空 list
            a.mov_imm32(T_RCX, 0)
            a.call("__rt_list_new")
            a.store(T_RAX, self.rbp, t2)
            a.mov_imm32(T_RAX, 1)
            a.store(T_RAX, self.rbp, t3)
            n0 = self._b_n
            self._b_n += 1
            a.label("__ag_lp_%d" % n0)
            a.load(T_RAX, self.rbp, t3)
            a.load(T_RCX, self.rbp, t0)
            a.alu_rr("cmp", T_RAX, T_RCX)
            a.jcc("jge", "__ag_dn_%d" % n0)
            # warg = argv[i]
            a.load(T_RAX, self.rbp, t1)
            a.load(T_RCX, self.rbp, t3)
            a.load_idx(T_RDX, T_RAX, T_RCX, 8)
            a.store(T_RDX, self.rbp, t4)
            # WideCharToMultiByte 转 UTF-8 到 wd0
            frame2 = self._sys_call_enter(4)
            a.mov_imm32(T_RCX, 65001)
            a.xor_rr(T_RDX, T_RDX)
            a.load(T_R8, self.rbp, t4)
            a.mov_imm64(T_R9, 0xFFFFFFFFFFFFFFFF)
            a.lea_mem(T_R10, self.rbp, wd0)
            a.store(T_R10, REG["rsp"], 32)
            a.mov_imm32(T_R10, SYS_WBUF_BYTES)
            a.store(T_R10, REG["rsp"], 40)
            a.xor_rr(T_R10, T_R10)
            a.store(T_R10, REG["rsp"], 48)
            a.store(T_R10, REG["rsp"], 56)
            a.call_rip("WideCharToMultiByte")
            self._sys_call_leave(frame2)
            # 托管字符串
            a.lea_mem(T_RCX, self.rbp, wd0)
            a.call("__rt_str_new")
            a.mov_rr(T_RDX, T_RAX)
            a.load(T_RCX, self.rbp, t2)
            a.call("__rt_list_append")
            # i++
            a.load(T_RAX, self.rbp, t3)
            a.alu_ri("add", T_RAX, 1)
            a.store(T_RAX, self.rbp, t3)
            a.jmp("__ag_lp_%d" % n0)
            a.label("__ag_dn_%d" % n0)
            a.load(T_RAX, self.rbp, t2)
            self._store_to(dst, T_RAX, fn.name)
            return
        if callee == "fileread":
            # CreateFileW 打开 -> GetFileSizeEx -> VirtualAlloc -> ReadFile -> 托管字符串
            idx = fn.body.index(ins)
            wj = self.sys_wbuf_map[(fn.name, idx)]
            wd0 = self._sys_wbuf_disp(wj, fn)
            self._sys_to_wide(aa[2], wd0, fn)
            th = self._sys_tmp_disp(0, fn)
            ts = self._sys_tmp_disp(1, fn)
            tb = self._sys_tmp_disp(2, fn)
            tr = self._sys_tmp_disp(3, fn)
            frame = self._sys_call_enter(3)
            a.lea_mem(T_RCX, self.rbp, wd0)
            a.mov_imm32(T_RDX, 0x80000000)
            a.mov_imm32(T_R8, 1)
            a.xor_rr(T_R9, T_R9)
            a.mov_imm32(T_R10, 3)
            a.store(T_R10, REG["rsp"], 32)
            a.mov_imm32(T_R10, 0x80)
            a.store(T_R10, REG["rsp"], 40)
            a.xor_rr(T_R10, T_R10)
            a.store(T_R10, REG["rsp"], 48)
            a.call_rip("CreateFileW")
            a.store(T_RAX, self.rbp, th)
            self._sys_call_leave(frame)
            frame = self._sys_call_enter(0)
            a.load(T_RCX, self.rbp, th)
            a.lea_mem(T_RDX, self.rbp, ts)
            a.call_rip("GetFileSizeEx")
            self._sys_call_leave(frame)
            frame = self._sys_call_enter(0)
            a.xor_rr(T_RCX, T_RCX)
            a.load(T_RDX, self.rbp, ts)
            a.alu_ri("add", T_RDX, 1)
            a.mov_imm32(T_R8, 0x3000)
            a.mov_imm32(T_R9, 4)
            a.call_rip("VirtualAlloc")
            a.store(T_RAX, self.rbp, tb)
            self._sys_call_leave(frame)
            frame = self._sys_call_enter(1)
            a.load(T_RCX, self.rbp, th)
            a.load(T_RDX, self.rbp, tb)
            a.load(T_R8, self.rbp, ts)
            a.lea_mem(T_R9, self.rbp, tr)
            a.xor_rr(T_R10, T_R10)
            a.store(T_R10, REG["rsp"], 32)
            a.call_rip("ReadFile")
            self._sys_call_leave(frame)
            frame = self._sys_call_enter(0)
            a.load(T_RCX, self.rbp, th)
            a.call_rip("CloseHandle")
            self._sys_call_leave(frame)
            # buf[size] = 0（NUL 终止）
            a.load(T_RAX, self.rbp, tb)
            a.load(T_RCX, self.rbp, ts)
            a.xor_rr(T_R10, T_R10)
            a.store_byte_idx(T_R10, T_RAX, T_RCX, 1)
            a.load(T_RCX, self.rbp, tb)
            a.call("__rt_str_new")
            self._store_to(dst, T_RAX, fn.name)
            return
        if callee == "filewrite":
            # CreateFileW(CREATE_ALWAYS) -> WriteFile -> CloseHandle，返回 True
            idx = fn.body.index(ins)
            wj = self.sys_wbuf_map[(fn.name, idx)]
            wd0 = self._sys_wbuf_disp(wj, fn)
            self._sys_to_wide(aa[2], wd0, fn)
            th = self._sys_tmp_disp(0, fn)
            tl = self._sys_tmp_disp(1, fn)   # 内容字节长度
            tw = self._sys_tmp_disp(2, fn)   # 已写字节
            # 内容字节长度 = __rt_strlen(content)（WriteFile 按字节，不能用计码点的 u8len）
            self._load_operand(aa[3], T_RCX, fn.name)
            a.call("__rt_strlen")
            a.store(T_RAX, self.rbp, tl)
            frame = self._sys_call_enter(3)
            a.lea_mem(T_RCX, self.rbp, wd0)
            a.mov_imm32(T_RDX, 0x40000000)
            a.mov_imm32(T_R8, 1)
            a.xor_rr(T_R9, T_R9)
            a.mov_imm32(T_R10, 2)
            a.store(T_R10, REG["rsp"], 32)
            a.mov_imm32(T_R10, 0x80)
            a.store(T_R10, REG["rsp"], 40)
            a.xor_rr(T_R10, T_R10)
            a.store(T_R10, REG["rsp"], 48)
            a.call_rip("CreateFileW")
            a.store(T_RAX, self.rbp, th)
            self._sys_call_leave(frame)
            frame = self._sys_call_enter(1)
            a.load(T_RCX, self.rbp, th)
            self._load_operand(aa[3], T_RDX, fn.name)
            a.load(T_R8, self.rbp, tl)
            a.lea_mem(T_R9, self.rbp, tw)
            a.xor_rr(T_R10, T_R10)
            a.store(T_R10, REG["rsp"], 32)
            a.call_rip("WriteFile")
            self._sys_call_leave(frame)
            frame = self._sys_call_enter(0)
            a.load(T_RCX, self.rbp, th)
            a.call_rip("CloseHandle")
            self._sys_call_leave(frame)
            a.mov_imm32(T_RAX, 1)
            self._store_to(dst, T_RAX, fn.name)
            return
        if callee == "filewritebytes":
            # filewritebytes(path, int_list)：把 0-255 整数列表按字节写文件。
            # VirtualAlloc 准备字节缓冲（不占栈），遍历 list 逐字节填入，再
            # CreateFileW + WriteFile，最后 VirtualFree，返回 True。
            idx = fn.body.index(ins)
            n = self._b_n
            self._b_n += 1
            lb_lp = "__fwb_lp_%d" % n
            lb_done = "__fwb_done_%d" % n
            wj = self.sys_wbuf_map[(fn.name, idx)]
            wd0 = self._sys_wbuf_disp(wj, fn)
            d_list = self._sys_tmp_disp(0, fn)
            d_n = self._sys_tmp_disp(1, fn)
            d_buf = self._sys_tmp_disp(2, fn)
            d_h = self._sys_tmp_disp(3, fn)
            d_i = self._sys_tmp_disp(4, fn)
            d_wr = self._sys_tmp_disp(5, fn)
            # 保存 list 指针，取长度 n
            self._load_operand(aa[3], T_RCX, fn.name)
            a.store(T_RCX, self.rbp, d_list)
            a.call("__rt_list_len")
            a.store(T_RAX, self.rbp, d_n)
            # buf = VirtualAlloc(0, n, MEM_COMMIT_RESERVE, PAGE_READWRITE)
            frame = self._sys_call_enter(0)
            a.xor_rr(T_RCX, T_RCX)
            a.load(T_RDX, self.rbp, d_n)
            a.mov_imm32(T_R8, MEM_COMMIT_RESERVE)
            a.mov_imm32(T_R9, PAGE_READWRITE)
            a.call_rip("VirtualAlloc")
            self._sys_call_leave(frame)
            a.store(T_RAX, self.rbp, d_buf)
            # i = 0
            a.xor_rr(T_RAX, T_RAX)
            a.store(T_RAX, self.rbp, d_i)
            a.label(lb_lp)
            # if i >= n -> done
            a.load(T_R10, self.rbp, d_i)
            a.load(T_R11, self.rbp, d_n)
            a.alu_rr("cmp", T_R10, T_R11)
            a.jcc("jae", lb_done)
            # RAX = list_get(list, i)
            frame = self._sys_call_enter(0)
            a.load(T_RCX, self.rbp, d_list)
            a.load(T_RDX, self.rbp, d_i)
            a.call("__rt_list_get")
            self._sys_call_leave(frame)
            # buf[i] = (byte) RAX
            a.load(T_R10, self.rbp, d_buf)
            a.load(T_R11, self.rbp, d_i)
            a.store_byte_idx(T_RAX, T_R10, T_R11, 1, 0)
            # i += 1
            a.load(T_RAX, self.rbp, d_i)
            a.alu_ri("add", T_RAX, 1)
            a.store(T_RAX, self.rbp, d_i)
            a.jmp(lb_lp)
            a.label(lb_done)
            # 路径转宽字符
            self._sys_to_wide(aa[2], wd0, fn)
            # CreateFileW（CREATE_ALWAYS）
            frame = self._sys_call_enter(3)
            a.lea_mem(T_RCX, self.rbp, wd0)
            a.mov_imm32(T_RDX, 0x40000000)
            a.mov_imm32(T_R8, 1)
            a.xor_rr(T_R9, T_R9)
            a.mov_imm32(T_R10, 2)
            a.store(T_R10, REG["rsp"], 32)
            a.mov_imm32(T_R10, 0x80)
            a.store(T_R10, REG["rsp"], 40)
            a.xor_rr(T_R10, T_R10)
            a.store(T_R10, REG["rsp"], 48)
            a.call_rip("CreateFileW")
            self._sys_call_leave(frame)
            a.store(T_RAX, self.rbp, d_h)
            # WriteFile(h, buf, n, &written, 0)
            frame = self._sys_call_enter(1)
            a.load(T_RCX, self.rbp, d_h)
            a.load(T_RDX, self.rbp, d_buf)
            a.load(T_R8, self.rbp, d_n)
            a.lea_mem(T_R9, self.rbp, d_wr)
            a.xor_rr(T_R10, T_R10)
            a.store(T_R10, REG["rsp"], 32)
            a.call_rip("WriteFile")
            self._sys_call_leave(frame)
            # CloseHandle(h)
            frame = self._sys_call_enter(0)
            a.load(T_RCX, self.rbp, d_h)
            a.call_rip("CloseHandle")
            self._sys_call_leave(frame)
            # VirtualFree(buf, 0, MEM_RELEASE)
            frame = self._sys_call_enter(0)
            a.load(T_RCX, self.rbp, d_buf)
            a.xor_rr(T_RDX, T_RDX)
            a.mov_imm32(T_R8, MEM_RELEASE)
            a.call_rip("VirtualFree")
            self._sys_call_leave(frame)
            a.mov_imm32(T_RAX, 1)
            self._store_to(dst, T_RAX, fn.name)
            return
        if callee == "system":
            # CreateProcessW 启动 cmd.exe /c "<cmd>"，等待并取退出码。
            # 帧布局（低地址 -> 高地址）：PI(24) | SI(104) | cmdline(1040)
            rsi, rdi = REG["rsi"], REG["rdi"]
            CMDLINE_BYTES = 1040
            SI_BYTES = 104
            PI_BYTES = 24
            frame = _align16(CMDLINE_BYTES + SI_BYTES + PI_BYTES)
            a.sub_rsp(frame)
            d_pi = -frame                            # -1168
            d_si = d_pi + PI_BYTES                   # -1144
            d_cmdline = d_si + SI_BYTES              # -1040
            # 拷贝宽前缀（28 字节 = 14 字符 "cmd.exe /S /c "）到命令行最低地址
            a.lea_rip(rsi, SYS_CMD_PREFIX)
            a.lea_mem(rdi, self.rbp, d_cmdline)
            a.mov_imm32(T_RCX, 28)
            a.rep_movsb()
            # 前引号：在 cmdline+28 写宽字符 0x22，整体包裹用户命令
            a.mov_imm32(T_RAX, 0x22)
            a.store_word16(T_RAX, self.rbp, d_cmdline + 28)
            # 用户命令 UTF-8 -> UTF-16，写到 cmdline+30
            d_append = d_cmdline + 30
            mb = self._sys_call_enter(2)
            a.mov_imm32(T_RCX, 65001)
            a.xor_rr(T_RDX, T_RDX)
            self._load_operand(aa[2], T_R8, fn.name)
            a.mov_imm64(T_R9, 0xFFFFFFFFFFFFFFFF)
            a.lea_mem(T_R10, self.rbp, d_append)
            a.store(T_R10, REG["rsp"], 32)
            a.mov_imm32(T_R10, 498)
            a.store(T_R10, REG["rsp"], 40)
            a.call_rip("MultiByteToWideChar")
            self._sys_call_leave(mb)
            # RAX = 写入的宽字符数 n；后引号写到 [rbp+d_append + n*2]
            a.shift_imm("shl", T_RAX, 1)
            a.lea_mem(T_R11, self.rbp, d_append)
            a.alu_rr("add", T_R11, T_RAX)
            a.mov_imm32(T_RCX, 0x22)
            a.store_word16(T_RCX, T_R11, 0)
            # 清零 STARTUPINFOW（rdi 向高地址写 13 qword = 104 字节），设 cb=104
            a.lea_mem(rdi, self.rbp, d_si)
            a.xor_rr(T_RAX, T_RAX)
            a.mov_imm32(T_RCX, 13)
            a.rep_stosq()
            a.store_imm32(self.rbp, d_si, 104)
            # CreateProcessW：10 参数，6 个栈参数
            cp = self._sys_call_enter(6)
            a.xor_rr(T_RCX, T_RCX)
            a.lea_mem(T_RDX, self.rbp, d_cmdline)
            a.xor_rr(T_R8, T_R8)
            a.xor_rr(T_R9, T_R9)
            a.xor_rr(T_R10, T_R10)
            a.store(T_R10, REG["rsp"], 32)
            a.store(T_R10, REG["rsp"], 40)
            a.store(T_R10, REG["rsp"], 48)
            a.store(T_R10, REG["rsp"], 56)
            a.lea_mem(T_R11, self.rbp, d_si)
            a.store(T_R11, REG["rsp"], 64)
            a.lea_mem(T_R11, self.rbp, d_pi)
            a.store(T_R11, REG["rsp"], 72)
            a.call_rip("CreateProcessW")
            nfail = self._b_n
            self._b_n += 1
            a.test_rr(T_RAX, T_RAX)
            a.jcc("je", "__sys_fail_%d" % nfail)
            self._sys_call_leave(cp)
            # WaitForSingleObject(pi.hProcess, INFINITE)
            wf = self._sys_call_enter(0)
            a.load(T_RCX, self.rbp, d_pi)
            a.mov_imm64(T_RDX, 0xFFFFFFFFFFFFFFFF)
            a.call_rip("WaitForSingleObject")
            self._sys_call_leave(wf)
            # GetExitCodeProcess(pi.hProcess, &code)，code 落在已无用的 SI 区
            ge = self._sys_call_enter(0)
            a.load(T_RCX, self.rbp, d_pi)
            a.lea_mem(T_RDX, self.rbp, d_si)
            a.call_rip("GetExitCodeProcess")
            self._sys_call_leave(ge)
            a.jmp("__sys_cont_%d" % nfail)
            # 失败路径：仍在 cp 帧内，取 GetLastError 作为返回值
            a.label("__sys_fail_%d" % nfail)
            a.call_rip("GetLastError")
            a.store(T_RAX, self.rbp, d_si)
            self._sys_call_leave(cp)
            a.label("__sys_cont_%d" % nfail)
            # CloseHandle(hThread), CloseHandle(hProcess)（句柄为 0 时调用无害）
            ch = self._sys_call_enter(0)
            a.load(T_RCX, self.rbp, d_pi + 8)
            a.call_rip("CloseHandle")
            a.load(T_RCX, self.rbp, d_pi)
            a.call_rip("CloseHandle")
            self._sys_call_leave(ch)
            a.load(T_RAX, self.rbp, d_si)
            a.add_rsp(frame)
            self._store_to(dst, T_RAX, fn.name)
            return
        if callee == "div":
            # 双参数整数 floor 除法：RCX=a, RDX=b → RAX=商
            self._load_operand(aa[2], T_RCX, fn.name)
            self._load_operand(aa[3], T_RDX, fn.name)
            a.call("__rt_int_div")
            self._store_to(dst, T_RAX, fn.name)
            return
        if callee == "range":
            # 归一化到 start/end/step 三参数：RCX=start, RDX=end, R8=step
            rargs = aa[2:]
            if len(rargs) == 1:
                s0, s1, s2 = Lit(0), rargs[0], Lit(1)
            elif len(rargs) == 2:
                s0, s1, s2 = rargs[0], rargs[1], Lit(1)
            else:
                s0, s1, s2 = rargs[0], rargs[1], rargs[2]
            self._load_operand(s0, T_RCX, fn.name)
            self._load_operand(s1, T_RDX, fn.name)
            self._load_operand(s2, T_R8, fn.name)
            a.call("__rt_range")
            self._store_to(dst, T_RAX, fn.name)
            return
        if callee == "cstr_to_str":
            # 原生 NUL 结尾 C 字符串指针 -> 托管字符串（独立拷贝，不持有原指针）
            self._load_operand(aa[2], T_RCX, fn.name)
            a.call("__rt_str_new")
            self._store_to(dst, T_RAX, fn.name)
            return
        x = aa[2]
        xt = self._operand_type(x, fn.name)
        idx = fn.body.index(ins)

        def buf_disp():
            k = self.strbuf_map[(fn.name, idx)]
            return self._strbuf_disp(k, fn)

        if callee == "len":
            self._load_operand(x, T_RCX, fn.name)
            if xt == T_LIST:
                a.call("__rt_list_len")
            elif xt == T_DICT:
                a.call("__rt_dict_len")
            else:
                a.call("__rt_u8len")
            self._store_to(dst, T_RAX, fn.name)
            return

        if callee == "ord":
            self._load_operand(x, T_RCX, fn.name)
            a.call("__rt_ord")
            self._store_to(dst, T_RAX, fn.name)
            return

        if callee == "chr":
            self._load_operand(x, T_RCX, fn.name)
            d = buf_disp()
            a.lea_mem(T_RDX, self.rbp, d)
            a.call("__rt_chr")
            # 栈缓冲复制到 GC 堆，使其可作 dict 键、存入容器并安全逃逸
            a.lea_mem(T_RCX, self.rbp, d)
            a.call("__rt_str_new")
            self._store_to(dst, T_RAX, fn.name)
            return

        if callee == "int":
            if xt in (T_INT, T_BOOL):
                self._load_operand(x, T_R10, fn.name)
                self._store_to(dst, T_R10, fn.name)
            elif xt == T_FLOAT:
                self._load_float_operand(x, XMM0, fn.name)
                a.cvttsd2si(T_RAX, XMM0)
                n = self._b_n
                self._b_n += 1
                a.mov_imm64(T_R10, 0x8000000000000000)
                a.alu_rr("cmp", T_RAX, T_R10)
                a.jcc("jne", "__bint_%d" % n)
                a.xor_rr(T_RAX, T_RAX)
                a.label("__bint_%d" % n)
                self._store_to(dst, T_RAX, fn.name)
            else:  # T_STR
                self._load_operand(x, T_RCX, fn.name)
                a.call("__rt_int_str")
                self._store_to(dst, T_RAX, fn.name)
            return

        # callee == "str"
        if xt == T_STR:
            self._load_operand(x, T_R10, fn.name)
            self._store_to(dst, T_R10, fn.name)
        elif xt == T_BOOL:
            self._load_operand(x, T_R10, fn.name)
            n = self._b_n
            self._b_n += 1
            a.test_rr(T_R10, T_R10)
            a.jcc("je", "__bstr_f_%d" % n)
            a.lea_rip(T_R10, self.pool.get("True"))
            a.jmp("__bstr_m_%d" % n)
            a.label("__bstr_f_%d" % n)
            a.lea_rip(T_R10, self.pool.get("False"))
            a.label("__bstr_m_%d" % n)
            self._store_to(dst, T_R10, fn.name)
        else:
            d = buf_disp()
            if xt == T_FLOAT:
                self._load_float_operand(x, XMM0, fn.name)
                a.movq_rr_xmm(T_RCX, XMM0)
                a.lea_mem(T_RDX, self.rbp, d)
                a.call("__rt_dtoa")
            else:
                # T_INT / T_UNKNOWN 统一按整数兜底，避免 unknown 误走浮点崩溃
                self._load_operand(x, T_RCX, fn.name)
                a.lea_mem(T_RDX, self.rbp, d)
                a.call("__rt_int_to_str")
            # 栈缓冲不是托管对象：复制到 GC 堆，使其可作 dict 键、存入容器并安全逃逸
            a.lea_mem(T_RCX, self.rbp, d)
            a.call("__rt_str_new")
            self._store_to(dst, T_RAX, fn.name)

    def _emit_print(self, ins, fn):
        a = self.asm
        args = ins.args
        last = len(args) - 1
        for i, x in enumerate(args):
            ty = self._operand_type(x, fn.name)
            if ty == T_LIST:
                raise ImporException(
                    "BackendError",
                    "原生后端暂不支持直接打印整个列表（第 %s 行）；请改用 `impor run`"
                    % ins.lineno, ins.lineno)
            if ty in (T_INT, T_UNKNOWN):
                self._load_operand(x, REG["rcx"], fn.name)
                a.lea_mem(REG["rdx"], self.rbp, self._intbuf_disp(fn))
                a.call("__rt_int_to_str")
                a.lea_mem(REG["rcx"], self.rbp, self._intbuf_disp(fn))
                a.mov_rr(REG["rdx"], REG["rax"])
                a.call("__rt_write")
            elif ty == T_BOOL:
                self._emit_print_bool(x, fn)
            elif ty == T_NONE:
                a.lea_rip(REG["rcx"], self.pool.get("None"))
                a.mov_imm32(REG["rdx"], 4)
                a.call("__rt_write")
            elif ty == T_STR:
                self._load_operand(x, REG["rcx"], fn.name)
                a.call("__rt_strlen")
                a.mov_rr(REG["rdx"], REG["rax"])
                self._load_operand(x, REG["rcx"], fn.name)
                a.call("__rt_write")
            elif ty == T_FLOAT:
                self._load_float_operand(x, XMM0, fn.name)
                a.movq_rr_xmm(T_RCX, XMM0)
                a.lea_mem(T_RDX, self.rbp, self._intbuf_disp(fn))
                a.call("__rt_dtoa")
                a.lea_mem(T_RCX, self.rbp, self._intbuf_disp(fn))
                a.mov_rr(T_RDX, T_RAX)
                a.call("__rt_write")
            if i != last:
                a.lea_rip(REG["rcx"], self.pool.get(" "))
                a.mov_imm32(REG["rdx"], 1)
                a.call("__rt_write")
        a.lea_rip(REG["rcx"], self.pool.get("\n"))
        a.mov_imm32(REG["rdx"], 1)
        a.call("__rt_write")

    def _emit_print_bool(self, x, fn):
        a = self.asm
        self._load_operand(x, REG["r10"], fn.name)
        a.test_rr(REG["r10"], REG["r10"])
        n = self._bool_n
        self._bool_n += 1
        a.jcc("je", "__pb_f_%d" % n)
        a.lea_rip(REG["rcx"], self.pool.get("True"))
        a.mov_imm32(REG["rdx"], 4)
        a.jmp("__pb_m_%d" % n)
        a.label("__pb_f_%d" % n)
        a.lea_rip(REG["rcx"], self.pool.get("False"))
        a.mov_imm32(REG["rdx"], 5)
        a.label("__pb_m_%d" % n)
        a.call("__rt_write")

    # ---------- 入口 ----------
    def _emit_start(self):
        a = self.asm
        if self.kernel:
            # 64 位落地：修段寄存器、换栈（0x400000），然后进 main。
            # main 返回后 hlt 死循环——内核没有"退出"这回事。
            from . import kern_rt
            a.label("_kstart64")
            a.raw(kern_rt.kstart64_bytes())
            a.call(self._fn_label(self.module.main.name))
            a.raw(kern_rt.halt_bytes())
            return
        if self.freestanding:
            # 裸机入口：没有 CRT、没有堆初始化、没有参数。
            # 约定：_start 直接进入模块主函数，返回后 exit(0)。
            #
            # 进程启动时 rsp 指向 argc，紧跟着是 argv[] 数组（含 argv[0] 程序路径）。
            # push rbp 之后：[rbp+8]=argc，[rbp+16]=&argv[0]。把它抄进 __os_args，
            # 供 os_argc/os_argv 读取——不去改函数调用约定，也不占用任何寄存器。
            a.label("_start")
            a.push(self.rbp)
            a.mov_rr(self.rbp, REG["rsp"])
            a.sub_rsp(48)
            a.load(REG["rax"], self.rbp, 8)
            a.lea_rip(REG["r10"], OS_ARGS_SYM)
            a.store(REG["rax"], REG["r10"], 0)
            a.lea_mem(REG["rax"], self.rbp, 16)
            a.store(REG["rax"], REG["r10"], 8)
            a.call(self._fn_label(self.module.main.name))
            from . import linux_rt
            linux_rt.emit_exit_imm(a, 0)
            return
        a.label("__start")
        a.push(self.rbp)
        a.mov_rr(self.rbp, REG["rsp"])
        a.sub_rsp(48)
        # 与 _start 同一套：把栈顶的 argc/argv 抄进 __os_args。
        # 5.20.0 之前只有裸机档填这两个槽，普通 --elf 里 os_argc() 直接报不可用。
        a.load(REG["rax"], self.rbp, 8)
        a.lea_rip(REG["r10"], OS_ARGS_SYM)
        a.store(REG["rax"], REG["r10"], 0)
        a.lea_mem(REG["rax"], self.rbp, 16)
        a.store(REG["rax"], REG["r10"], 8)
        a.mov_rr(REG["rcx"], self.rbp)
        a.call("__rt_heap_init")
        a.call(self._fn_label(self.module.main.name))
        if self.target == "linux":
            from . import linux_rt
            linux_rt.emit_exit_imm(a, 0)
        else:
            a.xor_rr(REG["rcx"], REG["rcx"])
            a.call_rip("ExitProcess")


# ============================================================
# 顶层入口
# ============================================================
def build_exe_from_module(module, target="win", freestanding=False, base=None,
                          kernel=False):
    return NativeEmitter(module, target, freestanding, base, kernel).build()


def build_elf_from_module(module, freestanding=False, base=None, kernel=False):
    return NativeEmitter(module, "linux", freestanding, base, kernel).build()


def build_exe_from_source(source, filename=None, target="win",
                          freestanding=False, base=None, kernel=False):
    from .ir_lower import lower_ast
    from .irop import optimize_module

    ast = parse_source(strip_header(source), filename)
    try:
        module = lower_ast(ast, filename)
    except IRError as e:
        raise ImporException(
            "BackendError",
            "原生后端暂不支持该语法（%s）；请改用 `impor run`" % e,
            getattr(e, "lineno", 0))
    optimize_module(module)
    return build_exe_from_module(module, target, freestanding, base, kernel)


def build_elf_from_source(source, filename=None, freestanding=False, base=None,
                          kernel=False):
    return build_exe_from_source(source, filename, target="linux",
                                 freestanding=freestanding, base=base,
                                 kernel=kernel)


class MemResult:
    """内存执行结果，字段对齐 subprocess.CompletedProcess（returncode/stdout/stderr）。"""
    __slots__ = ("returncode", "stdout", "stderr")

    def __init__(self, returncode, stdout, stderr=b""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def run_source_in_memory(source, filename=None):
    """在本进程可执行内存中编译并运行源码，返回 MemResult（无需 CreateProcess）。"""
    from .ir_lower import lower_ast
    from .irop import optimize_module
    from . import memloader

    ast = parse_source(strip_header(source), filename)
    try:
        module = lower_ast(ast, filename)
    except IRError as e:
        raise ImporException(
            "BackendError",
            "原生后端暂不支持该语法（%s）；请改用 `impor run`" % e,
            getattr(e, "lineno", 0))
    optimize_module(module)
    emitter = NativeEmitter(module)
    pe = emitter.build()
    main_rva = TEXT_RVA + emitter.asm.labels["__fn___main__"]
    base, _ = memloader.load_pe(pe)
    init_rva = TEXT_RVA + emitter.asm.labels["__rt_heap_init"]
    rc, out = memloader.capture_run(base, main_rva, init_rva=init_rva)
    return MemResult(rc, out)
