# -*- coding: utf-8 -*-
"""VEH 跑 gen2 编译 t0：hook IAT 的 GetCommandLineA 喂构造命令行，挂 VEH 抓真实崩溃点。"""
import ctypes
import struct
import sys

sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0")
from impor.memloader import load_pe
import pe_util

G2 = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\n64c_gen2.exe"
T0 = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\t0.impor"
OUT = r"C:\impor_diag\t0_g2.exe"

data = open(G2, "rb").read()
pe, opt, entry, image_base, sections = pe_util.parse(data)

# --- 解析导入表，找 GetCommandLineA 的 IAT slot RVA ---
dd = opt + 112
imp_rva = pe_util.u32(data, dd + 8)
iid_off = pe_util.rva_to_off(sections, imp_rva)
target_slot_rva = None
while True:
    ilt, tds, fwd, name_rva, first_thunk = struct.unpack_from("<IIIII", data, iid_off)
    if name_rva == 0 and ilt == 0:
        break
    thunk = pe_util.rva_to_off(sections, ilt)
    n = 0
    while True:
        val = pe_util.u64(data, thunk)
        if val == 0:
            break
        if not (val & 0x8000000000000000):
            fn = pe_util.read_cstr(data, pe_util.rva_to_off(sections, val) + 2)
            if fn == "GetCommandLineA":
                target_slot_rva = first_thunk + 8 * n
        thunk += 8
        n += 1
    iid_off += 20
print("GetCommandLineA IAT slot rva", hex(target_slot_rva))

base, image_size = load_pe(data)
print("loaded at", hex(base), "entry rva", hex(entry))

# --- 构造假命令行 ---
cmd = '"g2" "%s" "%s"' % (T0, OUT)
buf = ctypes.create_string_buffer(cmd.encode("gbk"), 512)
buf_addr = ctypes.addressof(buf)
print("cmd buf addr", hex(buf_addr), "cmd", cmd)
globals()["_buf"] = buf

# 原生 stub: mov rax, imm64 (48 B8 ..) ; ret (C3)
stub = b"\x48\xb8" + struct.pack("<Q", buf_addr) + b"\xc3"
k32 = ctypes.windll.kernel32
k32.VirtualAlloc.restype = ctypes.c_void_p
stub_mem = k32.VirtualAlloc(0, 64, 12288, 0x40)  # RWX
ctypes.memmove(stub_mem, stub, len(stub))
print("native stub at", hex(stub_mem))

# 替换 IAT slot
slot_addr = base + target_slot_rva
ctypes.c_ulonglong.from_address(slot_addr).value = stub_mem
print("patched IAT at", hex(slot_addr), "readback", hex(ctypes.c_ulonglong.from_address(slot_addr).value))

# --- VEH ---
C = {"rax": 0x78, "rcx": 0x80, "rdx": 0x88, "rbx": 0x90, "rsp": 0x98,
     "rbp": 0xA0, "rsi": 0xA8, "rdi": 0xB0, "r8": 0xB8, "r9": 0xC0,
     "r10": 0xC8, "r11": 0xD0, "rip": 0xF8}


def cb(ptr):
    er = ctypes.c_void_p.from_address(ptr).value
    ctx = ctypes.c_void_p.from_address(ptr + 8).value
    code = ctypes.c_ulong.from_address(er).value
    addr = ctypes.c_void_p.from_address(er + 16).value
    rip = ctypes.c_ulonglong.from_address(ctx + C["rip"]).value
    rsp = ctypes.c_ulonglong.from_address(ctx + C["rsp"]).value
    print("EXC code", hex(code), "addr", hex(addr) if addr else addr, "rip rva", hex(rip - base))
    for nm, off in C.items():
        v = ctypes.c_ulonglong.from_address(ctx + off).value
        print("  ", nm, hex(v))
    for s in range(24):
        v = ctypes.c_ulonglong.from_address(rsp + 8 * s).value
        tag = ""
        if base <= v < base + image_size:
            tag = " rva " + hex(v - base)
        print("   stack", s, hex(v) + tag)
    return 0


HC = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p)
hcb = HC(cb)
globals()["_hcb"] = hcb
k32.AddVectoredExceptionHandler.restype = ctypes.c_void_p
k32.AddVectoredExceptionHandler(1, hcb)

rc = ctypes.cast(base + entry, ctypes.CFUNCTYPE(ctypes.c_int64))()
print("returned", rc)
