# -*- coding: utf-8 -*-
import sys
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0")
from impor.interpreter import parse_source

cases = [
    'def f() { if k == 92 { set out = out + "\\b" } else if k == 126 { set out = "x" } }',
    'def f() { if k == 92 { set out = "ab" } else { set out = "c" } }',
    'def f() { if k == 92 { set out = out + "\\b" } else { set out = "c" } }',
]
for src in cases:
    try:
        parse_source(src, "t.impor")
        print("OK  :", repr(src))
    except Exception as e:
        print("ERR :", repr(src), "->", e)
