# -*- coding: utf-8 -*-
"""通用 VEH 加载器：加载任意 PE，挂 VEH 打印崩溃点，不 hook 任何 IAT。"""
import ctypes
import sys

sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0")
from impor.memloader import load_pe
import pe_util

k32 = ctypes.windll.kernel32
path = sys.argv[1]
data = open(path, "rb").read()
pe, opt, entry, base0, sections = pe_util.parse(data)
base, image_size = load_pe(data)
print("loaded at", hex(base), "entry rva", hex(entry))

C = {"rax": 0x78, "rcx": 0x80, "rdx": 0x88, "rbx": 0x90, "rsp": 0x98,
     "rbp": 0xA0, "rsi": 0xA8, "rdi": 0xB0, "r8": 0xB8, "r9": 0xC0,
     "r10": 0xC8, "r11": 0xD0, "rip": 0xF8}


def cb(ptr):
    er = ctypes.c_void_p.from_address(ptr).value
    ctx = ctypes.c_void_p.from_address(ptr + 8).value
    code = ctypes.c_ulong.from_address(er).value
    addr = ctypes.c_void_p.from_address(er + 16).value
    print("EXC code", hex(code), "addr", hex(addr) if addr else addr)
    for nm, off in C.items():
        v = ctypes.c_ulonglong.from_address(ctx + off).value
        print("  ", nm, hex(v))
    rsp = ctypes.c_ulonglong.from_address(ctx + C["rsp"]).value
    rbp = ctypes.c_ulonglong.from_address(ctx + C["rbp"]).value
    for s in range(6):
        print("   stack", s, hex(ctypes.c_ulonglong.from_address(rsp + 8 * s).value))
    for d in range(6):
        try:
            old = ctypes.c_ulonglong.from_address(rbp).value
            ret = ctypes.c_ulonglong.from_address(rbp + 8).value
            print("   frame", d, "rbp", hex(rbp), "ret", hex(ret))
            rbp = old
        except Exception as e:
            print("   frame err", e)
            break
    return 0


HC = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p)
hcb = HC(cb)
globals()["_h"] = hcb
k32.AddVectoredExceptionHandler.restype = ctypes.c_void_p
k32.AddVectoredExceptionHandler(1, hcb)

rc = ctypes.cast(base + entry, ctypes.CFUNCTYPE(ctypes.c_int64))()
print("returned", rc)
