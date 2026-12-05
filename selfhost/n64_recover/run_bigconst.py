# -*- coding: utf-8 -*-
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0")
from impor.memloader import load_pe, capture_run

data = open(os.path.join(HERE, "test_bigconst.exe"), "rb").read()
base, size = load_pe(data)
rc, out = capture_run(base, 0x4a89, init_rva=0x2eb0)
print("rc", rc)
print("out", out.decode("utf-8", "replace"))
