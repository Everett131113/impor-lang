# -*- coding: utf-8 -*-
"""当前 gen2(ANSI/bump) 的 VEH 驱动：hook GetCommandLineA 注入命令行，
hook ExitProcess 为 ret 桩，调用真实 entry，VEH 记录首次访问违例。"""
import ctypes
import os
import struct
import sys

sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0")
from impor.memloader import load_pe
import pe_util

k32 = ctypes.windll.kernel32
HERE = os.path.dirname(os.path.abspath(__file__))
FRONT = os.path.join(os.path.dirname(HERE), "n64_front")
DIAG = os.path.join(HERE, "veh2_diag.txt")

C_RAX, C_RCX, C_RDX, C_RBX = 0x78, 0x80, 0x88, 0x90
C_RSP, C_RBP, C_RSI, C_RDI = 0x98, 0xA0, 0xA8, 0xB0
C_R8, C_R9, C_R10, C_R11 = 0xB8, 0xC0, 0xC8, 0xD0
C_RIP = 0xF8

if os.path.exists(DIAG):
    os.remove(DIAG)
records = []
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
            hex(code), hex(addr) if isinstance(addr, int) else addr,
            hex(rip))]
        for k in ("rax", "rcx", "rdx", "rbx", "rbp", "rsi", "rdi",
                  "r8", "r9", "r10", "r11", "rsp"):
            lines.append("   %s %s" % (k, hex(regs[k])))
        # 栈回溯：list_len 已 push rbp，[rsp+8]=返回地址
        for slot in range(0, 12):
            sv = ctypes.c_ulonglong.from_address(regs["rsp"] + 8 * slot).value
            lines.append("   stack[%d] %s" % (slot, hex(sv)))
        # rbp 帧链回溯：[rbp]=旧rbp, [rbp+8]=返回地址
        try:
            fp = regs["rbp"]
            for depth in range(0, 8):
                if fp == 0 or fp < 0x10000: break
                oldfp = ctypes.c_ulonglong.from_address(fp).value
                retaddr = ctypes.c_ulonglong.from_address(fp + 8).value
                lines.append("   frame[%d] rbp=%s ret=%s" % (depth, hex(fp), hex(retaddr)))
                fp = oldfp
        except Exception as e2:  # noqa
            lines.append("   frame walk error %s" % e2)
        with open(DIAG, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception as e:  # noqa
        with open(DIAG, "a", encoding="utf-8") as f:
            f.write("handler error %s\n" % e)
    return 0  # CONTINUE_SEARCH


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
                fn = pe_util.read_cstr(data,
                                       pe_util.rva_to_off(sections, val) + 2)
                if fn == target:
                    return slot_rva
            thunk_rva += 8
            slot_rva += 8
        iid_rva += 20
    return None


def main():
    diag_dir = r"C:\impor_diag"
    if not os.path.isdir(diag_dir):
        os.makedirs(diag_dir)
    src = os.path.join(diag_dir, "t0.impor")
    with open(src, "wb") as f:
        f.write(b"print(42)\n")
    out = os.path.join(diag_dir, "t0_veh_out.exe")
    if os.path.exists(out):
        os.remove(out)
    gen2_path = os.path.join(FRONT, "n64c_gen2.exe")
    data = open(gen2_path, "rb").read()
    pe, opt, entry, base0, sections = pe_util.parse(data)
    base, image_size = load_pe(data)
    print("gen2 loaded at", hex(base), "entry rva", hex(entry))

    hcb = HANDLER(veh_handler)
    globals()["_hcb"] = hcb
    k32.AddVectoredExceptionHandler.restype = ctypes.c_void_p
    k32.AddVectoredExceptionHandler(1, hcb)

    # 可执行桩：ret (0xC3)
    stub = k32.VirtualAlloc(None, 64, 0x3000, 0x40)
    ctypes.memmove(stub, b"\xc3", 1)

    # hook ExitProcess -> ret 桩
    ep_slot = find_iat_slot_rva(data, "ExitProcess")
    struct.pack_into("<Q", (ctypes.c_char * 8).from_address(base + ep_slot),
                     0, stub)

    # hook GetCommandLineA -> 返回伪造 ANSI 命令行
    cmd = 'n64c.exe "%s" "%s"' % (src, out)
    abuf = ctypes.create_string_buffer(cmd.encode("ascii"))
    globals()["_abuf"] = abuf
    GETCMD = ctypes.CFUNCTYPE(ctypes.c_char_p)
    gcb = GETCMD(lambda: ctypes.cast(abuf, ctypes.c_char_p).value)
    globals()["_gcb"] = gcb
    gc_slot = find_iat_slot_rva(data, "GetCommandLineA")
    struct.pack_into("<Q", (ctypes.c_char * 8).from_address(base + gc_slot),
                     0, ctypes.cast(gcb, ctypes.c_void_p).value)

    try:
        rc = ctypes.cast(base + entry, ctypes.CFUNCTYPE(ctypes.c_int64))()
        print("entry returned", rc)
    except OSError as e:
        print("call raised:", e)
    print("out exists:", os.path.exists(out))
    print("VEH records:", len(records))


if __name__ == "__main__":
    main()
