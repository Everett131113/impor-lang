# -*- coding: utf-8 -*-
import os
import sys

ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "selfhost", "n64_recover"))
from impor.memloader import load_pe, capture_run
import pe_util

path = os.path.join(HERE, "parse_test.exe")
data = open(path, "rb").read()
base, size = load_pe(data)
pe, opt, entry, image_base, sections = pe_util.parse(data)
print("entry", hex(entry))
# 读 entry 处字节，找 e8 call 目标
off = pe_util.rva_to_off(sections, entry)
import struct
calls = []
i = 0
while i < 40:
    if data[off + i] == 0xE8:
        rel = struct.unpack_from("<i", data, off + i + 1)[0]
        tgt = entry + i + 5 + rel
        calls.append(tgt)
    i += 1
print("calls", [hex(c) for c in calls])
init_rva, main_rva = calls[0], calls[1]
rc, out = capture_run(base, main_rva, init_rva=init_rva)
open(os.path.join(HERE, "parse_out.txt"), "wb").write(out)
print("rc", rc, "bytes", len(out))
