# -*- coding: utf-8 -*-
import sys
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0")
from impor.interpreter import parse_source

cases = [
    # 单行
    'while is_op("a") or is_op("b") or is_op("c") { x = 1 }',
    # 跨行，行尾以 or 结束
    'while is_op("a") or is_op("b") or\n is_op("c") { x = 1 }',
    # 跨行 if
    'if is_op("a") or is_op("b") or\n is_op("c") { x = 1 }',
]
for i, src in enumerate(cases):
    try:
        parse_source(src, "t.impor")
        print("OK  ", i)
    except Exception as e:
        print("ERR ", i, "->", e)
