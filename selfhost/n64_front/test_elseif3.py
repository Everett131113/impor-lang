# -*- coding: utf-8 -*-
import sys
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0")
from impor.interpreter import parse_source

cases = [
    # 多行 if/else if
    'if a {\n  set out = "b"\n} else if c {\n  set out = "d"\n}',
    # 多行，含 \\b
    'if a {\n  set out = out + "\\b"\n} else if c {\n  set out = "d"\n}',
    # while 内的多行 if 链（贴近 esc_str）
    'while i < 3 {\n  if a {\n    set out = "b"\n  } else if c {\n    set out = "d"\n  }\n}',
    # 完整 esc_str 结构
    'while i < 3 {\n  var k = i\n  if k == 92 {\n    set out = out + "\\b"\n  } else if k == 126 {\n    set out = "w"\n  } else {\n    set out = "z"\n  }\n  set i = i + 1\n}',
]
for i, src in enumerate(cases):
    try:
        parse_source(src, "t.impor")
        print("OK  ", i)
    except Exception as e:
        print("ERR ", i, "->", e)
