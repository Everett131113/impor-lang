# -*- coding: utf-8 -*-
import sys
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0")
from impor.interpreter import parse_source

cases = [
    'if a { set out = out + "\\b" } else if b { set out = "x" } else { set out = "y" }',
    'if a { set out = out + "\\b" } else if b { set out = "x" }',
    'if a { set out = out + "b" } else if b { set out = "x" }',
    'if a { set out = out + "\\b" } else { set out = "y" }',
]
for i, src in enumerate(cases):
    try:
        parse_source(src, "t.impor")
        print("OK  ", i)
    except Exception as e:
        print("ERR ", i, "->", e)
