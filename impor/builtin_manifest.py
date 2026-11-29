# -*- coding: utf-8 -*-
"""内建函数的唯一注册表。

历史问题：`impor.builtins.make_builtins()` 注册解释器运行时函数，
`impor.runtime` 另有一份转译产物可见的函数清单。两边靠人肉同步，
3.6.15 打包时就漏了 `fileexists` / `json_encode` 等六个函数。

从 3.6.16 起，所有内建名字只在这里登记：

- `RUNTIME_BUILTINS`：转译产物通过 `from impor.runtime import *` 必须能拿到；
  `impor.runtime` 导入时会自检，缺一个就立刻 ImportError，打包阶段就会暴露。
- `HOST_BUILTINS`：由 Python 宿主直接提供，不额外导出（如 print/len/int）。
- `INTERPRETER_ONLY_BUILTINS`：依赖解释器状态、沙盒、FFI 或宿主动态环境，
  编译产物不承诺提供。

`impor.builtins.make_builtins()` 启动时也会与 `ALL_BUILTINS` 对账：
新增内建却忘了登记，解释器直接报错，而不是等用户双击 exe 才发现。
"""

RUNTIME_BUILTINS = frozenset({
    "angle", "args", "arrappend", "arrdup", "arrfill", "arrfind",
    "arrpop", "arrrev", "breakpoint", "clamp", "clock", "distance", "div",
    "exedir", "exit", "expect", "filecat", "fileexists", "filemkdir", "filemv", "fileread",
    "filewrite", "filelist", "fps", "frame", "hash", "import_path", "inputstr",
    "json_decode", "json_encode", "lerp", "lower", "max_arr", "min_arr",
    "now", "open", "pause", "randi", "randstr", "range", "readln",
    "regex_match", "remap", "rgb", "seed", "shuffle", "sign", "sleep", "snapshot",
    "strcut", "strfind", "strjoin", "strlines", "strpad", "strreplace", "sum_arr", "to_num", "to_str",
    "filelines",
    "trim", "type", "type_of", "upper", "vec2", "wait", "watch",
    "writeln", "ffi_open", "ffi_call",
    # 4.2：并发（解释器走 threading，C 后端走 Win32/pthread，语义见 rt_concurrency.py）
    "thread_spawn", "thread_join", "thread_alive", "thread_id", "cpu_count",
    "mutex_new", "mutex_lock", "mutex_unlock", "mutex_trylock",
    # 4.3.1：条件变量（挂起/唤醒，替代轮询等待）
    "cond_new", "cond_wait", "cond_wait_ms", "cond_notify", "cond_notify_all",
    "atomic_new", "atomic_load", "atomic_store", "atomic_add", "atomic_sub",
    "atomic_exchange", "atomic_cas",
    # 5.15：子进程句柄（解释器走 subprocess，C 后端走 CreateProcessW + 句柄表）
    "proc_spawn", "proc_wait", "proc_kill",
    # 4.5：码点转换（解释器与 C 运行时同一口径，按 Unicode 码点而非字节）
    "ord", "chr",
    # 5.2：字符串/数组/数值/函数式补充
    "strsplit", "strcount", "strstart", "strend",
    "arrinsert", "arrremove", "arrsort", "arrcount",
    "round", "floor", "ceil",
    "any", "all", "map", "filter", "zip", "enumerate",
})

HOST_BUILTINS = frozenset({
    "abs", "input", "int", "len", "list", "max", "min", "print", "str",
})

INTERPRETER_ONLY_BUILTINS = frozenset({
    "autogc", "ffi_alloc", "ffi_alloc_str", "ffi_buffer_size",
    "ffi_buffers", "ffi_read_f64", "ffi_read_i64",
    "ffi_read_str", "ffi_read_str_at", "ffi_write_f64", "ffi_write_i64", "ffi_write_str",
    "filesize", "filewritebytes", "gc", "mem", "memstats", "mem_get8",
    "regex_find", "regex_replace", "reload", "run_tasks",
    "system", "task_status",
})

ALL_BUILTINS = RUNTIME_BUILTINS | HOST_BUILTINS | INTERPRETER_ONLY_BUILTINS


def check_interpreter_names(names):
    """解释器注册表与唯一清单对账；返回 (缺失, 多出)。"""
    names = set(names)
    return sorted(ALL_BUILTINS - names), sorted(names - ALL_BUILTINS)


def check_runtime_namespace(namespace):
    """转译运行时命名空间自检；返回缺失的运行时内建。"""
    return sorted(n for n in RUNTIME_BUILTINS if not callable(namespace.get(n)))
