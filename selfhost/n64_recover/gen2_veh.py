# -*- coding: utf-8 -*-
"""带 VEH 的 gen2 驱动：捕获异常，记录 RIP 与寄存器。"""
import ctypes
import os
import struct
import sys
from ctypes import wintypes

sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0")
from impor.memloader import load_pe, call_func
import pe_util

k32 = ctypes.windll.kernel32

HERE = os.path.dirname(os.path.abspath(__file__))

# CONTEXT 偏移
C_RAX, C_RCX, C_RDX, C_RBX = 0x78, 0x80, 0x88, 0x90
C_RSP, C_RBP, C_RSI, C_RDI = 0x98, 0xA0, 0xA8, 0xB0
C_R8, C_R9, C_R10, C_R11 = 0xB8, 0xC0, 0xC8, 0xD0
C_RIP = 0xF8

records = []

DIAG_FILE = os.path.join(HERE, "veh_diag.txt")

HANDLER = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p)


def veh_handler(ptr):
    try:
        er = ctypes.c_void_p.from_address(ptr).value
        ctx = ctypes.c_void_p.from_address(ptr + 8).value
        code = ctypes.c_ulong.from_address(er).value
        addr = ctypes.c_void_p.from_address(er + 16).value
        rip = ctypes.c_ulonglong.from_address(ctx + C_RIP).value
        regs = {}
        for nm, off in (("rax", C_RAX), ("rcx", C_RCX), ("rdx", C_RDX),
                        ("rbx", C_RBX), ("rsp", C_RSP), ("rbp", C_RBP),
                        ("rsi", C_RSI), ("rdi", C_RDI), ("r8", C_R8),
                        ("r9", C_R9), ("r10", C_R10), ("r11", C_R11)):
            regs[nm] = ctypes.c_ulonglong.from_address(ctx + off).value
        records.append((code, addr, rip, regs))
        lines = ["code %s exaddr %s rip %s" % (
            hex(code),
            hex(addr) if isinstance(addr, int) else addr, hex(rip))]
        for k in ("rax", "rcx", "rdx", "rbx", "rbp", "rsi", "rdi",
                  "r8", "r9", "r10", "r11", "rsp"):
            lines.append("   %s %s" % (k, hex(regs[k])))
        with open(DIAG_FILE, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception as e:  # noqa
        with open(DIAG_FILE, "a", encoding="utf-8") as f:
            f.write("handler error %s\n" % e)
    return 0  # EXCEPTION_CONTINUE_SEARCH


def find_iat_slot_rva(data, target):
    pe, opt, entry, base, sections = pe_util.parse(data)
    dd = opt + 112
    imp_rva = pe_util.u32(data, dd + 8)
    iid_rva = imp_rva
    while True:
        ilt, tds, fwd, name_rva, iat_rva = struct.unpack_from(
            "<IIIII", data, pe_util.rva_to_off(sections, iid_rva))
        if name_rva == 0 and ilt == 0:
            break
        thunk_rva, slot_rva = ilt, iat_rva
        while True:
            val = pe_util.u64(data, pe_util.rva_to_off(sections, thunk_rva))
            if val == 0:
                break
            if not (val & 0x8000000000000000):
                fn = pe_util.read_cstr(
                    data, pe_util.rva_to_off(sections, val) + 2)
                if fn == target:
                    return slot_rva
            thunk_rva += 8
            slot_rva += 8
        iid_rva += 20
    return None


def main():
    src = os.path.join(HERE, "T0.impor")
    out = os.path.join(HERE, "T0_out.exe")
    if os.path.exists(out):
        os.remove(out)
    data = open(os.path.join(HERE, "n64c_gen2.exe"), "rb").read()
    pe, opt, entry, base0, sections = pe_util.parse(data)
    base, image_size = load_pe(data)
    print("gen2 loaded at", hex(base))

    hcb = HANDLER(veh_handler)
    globals()["_hcb"] = hcb
    k32.AddVectoredExceptionHandler.restype = ctypes.c_void_p
    k32.AddVectoredExceptionHandler(1, hcb)

    slot_rva = find_iat_slot_rva(data, "GetCommandLineW")
    cmdline = 'n64c.exe "%s" "%s"' % (src, out)
    wbuf = ctypes.create_unicode_buffer(cmdline)
    GETCMD = ctypes.CFUNCTYPE(ctypes.c_wchar_p)

    def fake_getcmd():
        return ctypes.cast(wbuf, ctypes.c_wchar_p).value

    gcb = GETCMD(fake_getcmd)
    globals()["_gcb"] = gcb
    globals()["_wbuf"] = wbuf
    cb_addr = ctypes.cast(gcb, ctypes.c_void_p).value
    struct.pack_into("<Q",
                     (ctypes.c_char * 8).from_address(base + slot_rva),
                     0, cb_addr)

    try:
        rc = call_func(base, 0x24e52)
        print("main rc", rc)
    except OSError as e:
        print("call raised:", e)
        rc = None
    print("out exists:", os.path.exists(out))
    print("== VEH records ==")
    for code, addr, rip, regs in records:
        print("code", hex(code) if isinstance(code, int) else code,
              "exaddr", hex(addr) if isinstance(addr, int) else addr,
              "rip", hex(rip))
        if regs:
            for k in ("rax", "rcx", "rdx", "rbx", "rbp", "rsi", "rdi",
                      "r8", "r9", "r10", "r11", "rsp"):
                print("   ", k, hex(regs[k]))


if __name__ == "__main__":
    main()
