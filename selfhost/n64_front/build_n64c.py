# -*- coding: utf-8 -*-
"""合并六件套（asm/pe/codegen/lexer/parser/main）构建完整 n64c 编译器。"""
import os
import sys

ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "selfhost", "n64_recover"))
from impor.native64 import build_exe_from_source

def rd(p):
    return open(p, encoding="utf-8").read()

n64c = os.path.join(ROOT, "selfhost", "n64c")
order = [
    os.path.join(n64c, "n64c_asm.impor"),
    os.path.join(n64c, "n64c_pe.impor"),
    os.path.join(n64c, "n64c_codegen.impor"),
    os.path.join(HERE, "n64_lexer.impor"),
    os.path.join(HERE, "n64_parser.impor"),
    os.path.join(HERE, "n64_main.impor"),
]
merged = "\n".join(rd(p) for p in order)
data = build_exe_from_source(merged, "n64c.impor")
out = os.path.join(HERE, "n64c.exe")
open(out, "wb").write(data)
print("built n64c.exe bytes", len(data))
