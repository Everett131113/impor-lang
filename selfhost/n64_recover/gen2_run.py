# -*- coding: utf-8 -*-
"""内存加载 gen2，hook GetCommandLineW 让它编译指定源文件。"""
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
        thunk_rva = ilt
        slot_rva = iat_rva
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
    gen2_path = os.path.join(HERE, "n64c_gen2.exe")
    data = open(gen2_path, "rb").read()
    base, image_size = load_pe(data)
    print("gen2 loaded at", hex(base))

    slot_rva = find_iat_slot_rva(data, "GetCommandLineW")
    print("GetCommandLineW iat slot rva", hex(slot_rva))

    # 伪造宽字符命令行（参数含空格，用引号）
    cmdline = 'n64c.exe "%s" "%s"' % (src, out)
    wbuf = ctypes.create_unicode_buffer(cmdline)
    GETCMD = ctypes.CFUNCTYPE(ctypes.c_wchar_p)

    def fake_getcmd():
        return ctypes.cast(wbuf, ctypes.c_wchar_p).value

    cb = GETCMD(fake_getcmd)
    globals()["_keep"] = (cb, wbuf)
    # 直接写回调地址到 IAT 槽
    cb_addr = ctypes.cast(cb, ctypes.c_void_p).value
    struct.pack_into("<Q",
                     (ctypes.c_char * 8).from_address(base + slot_rva),
                     0, cb_addr)

    # 重定向 stdout
    saved = k32.GetStdHandle(-11)
    rd, wr = wintypes.HANDLE(), wintypes.HANDLE()
    k32.CreatePipe(ctypes.byref(rd), ctypes.byref(wr), None, 0)
    k32.SetStdHandle(-11, wr)
    rc = call_func(base, 0x24e52)
    k32.SetStdHandle(-11, saved)
    k32.CloseHandle(wr)
    chunks = []
    buf = ctypes.create_string_buffer(4096)
    got = wintypes.DWORD()
    while True:
        ok = k32.ReadFile(rd, buf, 4096, ctypes.byref(got), None)
        if not ok or got.value == 0:
            break
        chunks.append(buf.raw[:got.value])
    k32.CloseHandle(rd)
    output = b"".join(chunks)
    print("main rc", rc)
    print("stdout:", output.decode("utf-8", "replace"))
    print("out exists:", os.path.exists(out),
          "size", os.path.getsize(out) if os.path.exists(out) else "-")


if __name__ == "__main__":
    main()
