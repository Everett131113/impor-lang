# -*- coding: utf-8 -*-
import sys
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0")
from impor.interpreter import parse_source

cases = [
    # 单行 if 块，换行后 else if
    'if a { set x = 1 }\nelse if b { set x = 2 }',
    # 单行 if 块，换行后 else
    'if a { set x = 1 }\nelse { set x = 2 }',
    # 多行 if 块，换行后 else if（对照）
    'if a {\n set x = 1\n}\nelse if b { set x = 2 }',
    # while 内：单行 if 后换行 else if
    'while i < 3 {\n  if a { set x = 1 }\n  else if b { set x = 2 }\n}',
]
for i, src in enumerate(cases):
    try:
        parse_source(src, "t.impor")
        print("OK  ", i)
    except Exception as e:
        print("ERR ", i, "->", e)
