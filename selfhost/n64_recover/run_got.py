# -*- coding: utf-8 -*-
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0")
from impor.memloader import load_pe, capture_run
import pe_util

path = os.path.join(HERE, "min42_got.exe")
data = open(path, "rb").read()
base, size = load_pe(data)
pe, opt, entry, image_base, sections = pe_util.parse(data)
print("entry", hex(entry))
rc, out = capture_run(base, 0x1595)
print("rc", rc, "out", out)
