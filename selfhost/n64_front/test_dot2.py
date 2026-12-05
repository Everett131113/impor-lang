# -*- coding: utf-8 -*-
"""点号用例：复用已验证的 e2e 框架，额外落盘 NIR。"""
import os
import sys
import struct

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

txt = 'var xs = []\nxs.append(1)\nprint(len(xs))'
pdir = os.path.join(HERE, "dot_cases")
os.makedirs(pdir, exist_ok=True)
srcp = os.path.join(pdir, "d1.impor")
open(srcp, "w", encoding="utf-8", newline="").write(txt)
nirp = os.path.join(HERE, "dot_got.nir").replace("\\", "/")
outp = os.path.join(HERE, "dot_got.exe").replace("\\", "/")

def impor_str(s):
    out = '"'
    for ch in s:
        if ch == '\\':
            out += '\\\\'
        elif ch == '"':
            out += '\\"'
        else:
            out += ch
    return out + '"'

driver = "\n".join([
    'var src = fileread(' + impor_str(srcp.replace("\\", "/")) + ')',
    'lex(src)',
    'var nir = parse_program()',
    'filewritebytes(' + impor_str(nirp) + ', ascii_bytes(nir))',
    'var pebytes = codegen_main(nir)',
    'filewritebytes(' + impor_str(outp) + ', pebytes)',
])
parts.append(driver)
data = build_exe_from_source("\n".join(parts), "d.impor")
base, size = load_pe(data)
pe0, opt, entry, ib, secs = pe_util.parse(data)
off = pe_util.rva_to_off(secs, entry)
calls = []
i = 0
while i < 40:
    if data[off + i] == 0xE8:
        rel = struct.unpack_from("<i", data, off + i + 1)[0]
        calls.append(entry + i + 5 + rel)
    i += 1
rc, out = capture_run(base, calls[1], init_rva=calls[0])
print("driver rc", rc, "log", out)
