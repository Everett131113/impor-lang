# -*- coding: utf-8 -*-
"""内存 PE 加载器：绕过 CreateProcess 拦截，在本进程内加载并执行 Impor 生成的 PE。

x64 内部引用全部 RIP 相对（位置无关），IAT 由本加载器填充，因此可在任意
可执行内存地址加载。调用 main 函数（而非 entry __start），避免 ExitProcess
终止当前 Python 进程。
"""
import ctypes
import struct
from ctypes import wintypes

k32 = ctypes.windll.kernel32
k32.VirtualAlloc.restype = ctypes.c_void_p
k32.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t,
                            wintypes.DWORD, wintypes.DWORD]

MEM_COMMIT = 0x1000
MEM_RESERVE = 0x2000
PAGE_EXECUTE_READWRITE = 0x40
IMAGE_ORDINAL_FLAG64 = 0x8000000000000000


def _u16(b, o):
    return struct.unpack_from("<H", b, o)[0]


def _u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


def _u64(b, o):
    return struct.unpack_from("<Q", b, o)[0]


def load_pe(pe_bytes):
    """加载 PE 到可执行内存，返回 (base, size_of_image)。"""
    pe = _u32(pe_bytes, 0x3C)
    nsec = _u16(pe_bytes, pe + 6)
    opt = pe + 24
    size_of_image = _u32(pe_bytes, opt + 56)
    image_base = struct.unpack_from("<Q", pe_bytes, opt + 24)[0]
    sec_off = opt + _u16(pe_bytes, pe + 20)
    sections = []
    for i in range(nsec):
        b = sec_off + i * 40
        vsize, rva, raw_size, raw_ptr = struct.unpack_from(
            "<IIII", pe_bytes, b + 8)
        sections.append((rva, vsize, raw_size, raw_ptr))

    base = k32.VirtualAlloc(ctypes.c_void_p(image_base), size_of_image,
                            MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE)
    if not base:
        base = k32.VirtualAlloc(None, size_of_image,
                                MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE)
    if not base:
        raise MemoryError("VirtualAlloc 失败")
    base = int(base)

    # 复制 PE 头（含数据目录），使内存镜像完整
    size_of_headers = _u32(pe_bytes, opt + 60)
    ctypes.memmove(ctypes.c_void_p(base),
                   pe_bytes[:size_of_headers], size_of_headers)

    for rva, vsize, raw_size, raw_ptr in sections:
        if raw_size == 0:
            continue
        ctypes.memmove(ctypes.c_void_p(base + rva),
                       pe_bytes[raw_ptr:raw_ptr + raw_size], raw_size)

    _resolve_imports(base, opt)
    return base, size_of_image


def _resolve_imports(base, opt):
    dd = opt + 112
    imp_rva, imp_size = struct.unpack_from("<II", _dd_bytes(base, dd + 8, 8))
    if imp_rva == 0:
        return
    k32.LoadLibraryA.restype = wintypes.HMODULE
    k32.LoadLibraryA.argtypes = [wintypes.LPCSTR]
    k32.GetProcAddress.restype = ctypes.c_void_p
    k32.GetProcAddress.argtypes = [wintypes.HMODULE, wintypes.LPCSTR]

    iid = imp_rva
    while True:
        rec = ctypes.string_at(base + iid, 20)
        ilt_rva, tds, fwd, name_rva, iat_rva = struct.unpack("<IIIII", rec)
        if name_rva == 0 and ilt_rva == 0:
            break
        name = _read_cstr(base, name_rva)
        mod = k32.LoadLibraryA(name.encode("ascii"))
        if not mod:
            raise OSError("无法加载 %s" % name)
        thunk, slot = ilt_rva, iat_rva
        while True:
            val = _u64(ctypes.string_at(base + thunk, 8), 0)
            if val == 0:
                break
            if val & IMAGE_ORDINAL_FLAG64:
                addr = k32.GetProcAddress(mod, ctypes.c_char_p(val & 0xFFFF))
            else:
                fn_name = _read_cstr(base, val + 2)
                addr = k32.GetProcAddress(mod, fn_name.encode("ascii"))
            if not addr:
                raise OSError("无法解析导入")
            struct.pack_into("<Q",
                            (ctypes.c_char * 8).from_address(base + slot),
                            0, addr)
            thunk += 8
            slot += 8
        iid += 20


def _dd_bytes(base, dd, n):
    return ctypes.string_at(base + dd, n)


def _read_cstr(base, rva):
    out = b""
    p = rva
    while True:
        ch = ctypes.string_at(base + p, 1)
        if ch == b"\x00":
            break
        out += ch
        p += 1
    return out.decode("latin-1")


def call_func(base, rva, restype=ctypes.c_int64):
    fn = ctypes.cast(base + rva, ctypes.CFUNCTYPE(restype))
    return fn()


def make_entry_trampoline(base, init_rva, main_rva):
    """生成位置无关的入口跳板：以自身 rbp 为栈底调用 init，再调用 main。

    模拟真实 PE 的 __start（push rbp; rcx=rbp; call heap_init; call main），
    但不调用 ExitProcess，因此可在本进程内安全执行。返回可执行入口地址。
    """
    from .x64asm import Asm
    RAX, RCX, RSP, RBP = 0, 1, 4, 5
    a = Asm()
    a.push(RBP)
    a.mov_rr(RBP, RSP)
    a.mov_rr(RCX, RBP)
    a.mov_imm64(RAX, base + init_rva)
    a.raw(b"\xff\xd0")                  # call rax
    a.mov_imm64(RAX, base + main_rva)
    a.raw(b"\xff\xd0")                  # call rax
    a.pop(RBP)
    a.ret()
    code = bytes(a.buf)
    addr = k32.VirtualAlloc(None, len(code),
                            MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE)
    if not addr:
        raise MemoryError("trampoline VirtualAlloc 失败")
    ctypes.memmove(ctypes.c_void_p(addr), code, len(code))
    return int(addr)


def _setup_handle_protos():
    k32.CreatePipe.restype = wintypes.BOOL
    k32.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE),
                              ctypes.POINTER(wintypes.HANDLE),
                              ctypes.c_void_p, wintypes.DWORD]
    k32.SetStdHandle.restype = wintypes.BOOL
    k32.SetStdHandle.argtypes = [wintypes.DWORD, wintypes.HANDLE]
    k32.GetStdHandle.restype = wintypes.HANDLE
    k32.GetStdHandle.argtypes = [wintypes.DWORD]
    k32.ReadFile.restype = wintypes.BOOL
    k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]


def capture_run(base, rva, restype=ctypes.c_int64, init_rva=None):
    """重定向 stdout 到匿名管道，调用 main，返回 (retcode, 输出 bytes)。

    init_rva 给定时，先经 trampoline 执行该初始化例程（heap_init），
    保证运行时全局状态（mark 栈、栈底）在 main 前就绪。
    """
    _setup_handle_protos()
    STD_OUTPUT_HANDLE = -11
    rd, wr = wintypes.HANDLE(), wintypes.HANDLE()
    if not k32.CreatePipe(ctypes.byref(rd, ), ctypes.byref(wr), None, 0):
        raise OSError("CreatePipe 失败")
    saved = k32.GetStdHandle(STD_OUTPUT_HANDLE)
    if not k32.SetStdHandle(STD_OUTPUT_HANDLE, wr):
        raise OSError("SetStdHandle 失败")
    try:
        if init_rva is not None:
            entry = make_entry_trampoline(base, init_rva, rva)
            rc = call_func(entry, 0, restype)
        else:
            rc = call_func(base, rva, restype)
    finally:
        k32.SetStdHandle(STD_OUTPUT_HANDLE, saved)
        k32.CloseHandle(wr)
    # 读取管道全部内容
    chunks = []
    buf = ctypes.create_string_buffer(4096)
    got = wintypes.DWORD()
    while True:
        ok = k32.ReadFile(rd, buf, 4096, ctypes.byref(got), None)
        if not ok or got.value == 0:
            break
        chunks.append(buf.raw[:got.value])
    k32.CloseHandle(rd)
    return rc, b"".join(chunks)
