# -*- coding: utf-8 -*-
"""诊断完整 n64c 编译时 _load_const 对大常量的处理。"""
import os
import sys

ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
sys.path.insert(0, ROOT)
from impor.interpreter import parse_source, strip_header
from impor.ir_lower import lower_ast
from impor.irop import optimize_module
from impor import native64
from impor.native64 import NativeEmitter

HERE = os.path.dirname(os.path.abspath(__file__))
n64c = os.path.join(ROOT, "selfhost", "n64c")
parts = []
for n in ("n64c_asm.impor", "n64c_pe.impor", "n64c_codegen.impor"):
    parts.append(open(os.path.join(n64c, n), encoding="utf-8").read())
src = "\n".join(parts)

orig = NativeEmitter._load_const
log = []


def patched(self, dst, v):
    if isinstance(v, int) and not isinstance(v, bool) and (v > 2147483647 or v < -2147483648):
        log.append((v, dst, "imm64" if not (0 <= v <= 0xFFFFFFFF) else "imm32"))
    return orig(self, dst, v)


NativeEmitter._load_const = patched
ast = parse_source(strip_header(src), "n64c.impor")
module = lower_ast(ast, "n64c.impor")
optimize_module(module)
em = NativeEmitter(module)
pe = em.build()
open(os.path.join(HERE, "diag_old3.exe"), "wb").write(pe)
print("pe size", len(pe))
print("large constants fed to _load_const:")
for v, dst, kind in log:
    print("  v", v, "dst", dst, kind)
