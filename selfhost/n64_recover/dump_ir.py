# -*- coding: utf-8 -*-
"""诊断 n64c_asm 里 append_le64 在优化后的 IR，检查 4294967296 常量。"""
import os
import sys

ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
sys.path.insert(0, ROOT)
from impor.interpreter import parse_source, strip_header
from impor.ir_lower import lower_ast
from impor.irop import optimize_module

HERE = os.path.dirname(os.path.abspath(__file__))
src = open(os.path.join(ROOT, "selfhost", "n64c", "n64c_asm.impor"), encoding="utf-8").read()
ast = parse_source(strip_header(src), "n64c_asm.impor")
module = lower_ast(ast, "n64c_asm.impor")
optimize_module(module)

for fn in module.funcs:
    if fn.name in ("append_le64", "append_le32"):
        print("=== ", fn.name, "params", fn.params)
        for ins in fn.body:
            print("  ", ins.op, ins.args)
