# -*- coding: utf-8 -*-
"""验证 CPython native64 后端对 2^32 常量的处理。"""
import os
import sys

ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
sys.path.insert(0, ROOT)
from impor.native64 import build_exe_from_source
from impor.memloader import load_pe, capture_run

HERE = os.path.dirname(os.path.abspath(__file__))

src = "var x = 4294967296\nprint(x)\n"
data = build_exe_from_source(src, "t.impor")
print("exe size", len(data))
open(os.path.join(HERE, "test_bigconst.exe"), "wb").write(data)
base, size = load_pe(data)
import pe_util
pe, opt, entry, image_base, sections = pe_util.parse(data)
print("entry", hex(entry))
