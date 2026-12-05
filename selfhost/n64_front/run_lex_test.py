# -*- coding: utf-8 -*-
import os
import sys
import traceback

ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "selfhost", "n64_recover"))
from impor.memloader import load_pe, capture_run
import pe_util

path = os.path.join(HERE, "lex_test.exe")
data = open(path, "rb").read()
try:
    base, size = load_pe(data)
    pe, opt, entry, image_base, sections = pe_util.parse(data)
    print("entry", hex(entry))
    rc, out = capture_run(base, 0x4a89, init_rva=0x2eb0)
    print("rc", rc, "outlen", len(out))
    open(os.path.join(HERE, "lex_out.txt"), "wb").write(out)
except Exception:
    traceback.print_exc()
