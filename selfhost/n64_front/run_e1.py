# -*- coding: utf-8 -*-
import os
import sys

ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "selfhost", "n64_recover"))
from impor.memloader import load_pe, capture_run

p = os.path.join(HERE, "e2e_out", "e1.exe")
d = open(p, "rb").read()
b, s = load_pe(d)
rc, out = capture_run(b, 0x1595)
print("rc", rc, "out", out)
