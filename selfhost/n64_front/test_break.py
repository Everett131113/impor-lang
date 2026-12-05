# -*- coding: utf-8 -*-
import sys
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0")
from impor.interpreter import parse_source

cases = [
    'while i < 3 { if x { break } }',
    'while i < 3 { if x { break } else { set i = i + 1 } }',
    'while i < 3 { if p_type() == 9 { break } }',
]
for i, src in enumerate(cases):
    try:
        parse_source(src, "t.impor")
        print("OK  ", i)
    except Exception as e:
        print("ERR ", i, "->", e)
