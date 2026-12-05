# -*- coding: utf-8 -*-
import sys
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0")
from impor.interpreter import parse_source

cases = [
    'if a { x = 1 } else { x = 2 }',
    'if a { x = 1 } else if b { x = 2 } else { x = 3 }',
    'if a { x = 1 } else if b { x = 2 } else if c { x = 3 } else { x = 4 }',
    'if a { x = 1 } else if b { x = 2 }',
]
for i, src in enumerate(cases):
    try:
        parse_source(src, "t.impor")
        print("OK  ", i)
    except Exception as e:
        print("ERR ", i, "->", e)
