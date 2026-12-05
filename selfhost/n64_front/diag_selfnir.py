# -*- coding: utf-8 -*-
"""lex+parse n64_lexer 自身，导出 NIR 并分析标签/调用配对。"""
import os
import sys

ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "selfhost", "n64_recover"))
from impor.native64 import build_exe_from_source
from impor.memloader import load_pe, capture_run
import pe_util

def rd(p):
    return open(p, encoding="utf-8").read()

n64c = os.path.join(ROOT, "selfhost", "n64c")
parts = [rd(os.path.join(n64c, x)) for x in
         ("n64c_asm.impor", "n64c_pe.impor", "n64c_codegen.impor")]
parts.append(rd(os.path.join(HERE, "n64_lexer.impor")))
parts.append(rd(os.path.join(HERE, "n64_parser.impor")))

target = os.path.join(HERE, "n64_lexer.impor").replace("\\", "/")
nir_out = os.path.join(HERE, "lex_self.nir").replace("\\", "/")
driver = "\n".join([
    'var src = fileread("' + target + '")',
    'lex(src)',
    'var nir = parse_program()',
    'filewritebytes("' + nir_out + '", ascii_bytes(nir))',
    'print("nir chars " + to_str(len(nir)))',
])
parts.append(driver)
data = build_exe_from_source("\n".join(parts), "d.impor")
base, size = load_pe(data)
pe, opt, entry, ib, secs = pe_util.parse(data)
import struct
off = pe_util.rva_to_off(secs, entry)
calls = []
i = 0
while i < 40:
    if data[off + i] == 0xE8:
        rel = struct.unpack_from("<i", data, off + i + 1)[0]
        calls.append(entry + i + 5 + rel)
    i += 1
rc, out = capture_run(base, calls[1], init_rva=calls[0])
print(out.decode())
