# -*- coding: utf-8 -*-
import os
import sys
import struct

ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "selfhost", "n64_recover"))
from impor.memloader import load_pe, capture_run
import pe_util

def find_main_rva(data, entry, secs):
    """entry(__start) 内第一条 E8 call 即 fn___main。"""
    off = pe_util.rva_to_off(secs, entry)
    i = 0
    while i < 30:
        if data[off + i] == 0xE8:
            rel = struct.unpack_from("<i", data, off + i + 1)[0]
            return entry + i + 5 + rel
        i += 1
    raise RuntimeError("main call not found")

lines = []
for f in ("d_pe1.exe", "d_pe3.exe", "d_pe2.exe"):
    p = os.path.join(HERE, f)
    data = open(p, "rb").read()
    base, size = load_pe(data)
    pe, opt, entry, ib, secs = pe_util.parse(data)
    main_rva = find_main_rva(data, entry, secs)
    rc, out = capture_run(base, main_rva)
    lines.append("%s main_rva=0x%x rc=%s out=%r" % (f, main_rva, rc, out))

open(os.path.join(HERE, "run_dpe.txt"), "w", encoding="utf-8").write("\n".join(lines))
print("\n".join(lines))
