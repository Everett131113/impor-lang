# -*- coding: utf-8 -*-
import os
import sys

ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
from impor.interpreter import parse_source
from impor.ir_lower import lower_ast

src = open(os.path.join(HERE, "lex_merged.impor"), encoding="utf-8").read()
ast = parse_source(src, "lex_merged.impor")
mod = lower_ast(ast)
def scan(fn, tag):
    for ins in fn.body:
        if ins.op == "TOSTR":
            print(tag, fn.name, "line", ins.lineno, ins)
for fn in mod.funcs:
    scan(fn, "fn")
if mod.main is not None:
    scan(mod.main, "main")
print("scan done")
