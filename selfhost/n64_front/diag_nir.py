# -*- coding: utf-8 -*-
"""对照：硬编码 NIR vs parse_program NIR，分别 codegen_main，比较 PE 长度。"""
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

src_path = os.path.join(HERE, "e2e_cases", "e1.impor").replace("\\", "/")
driver = "\n".join([
    'var src = fileread("' + src_path + '")',
    'var hard = "FN~__main\\nCN~a~I~42\\nPR~a\\nEN\\n"',
    'var pe1 = codegen_main(hard)',
    'print("hard pe len " + to_str(len(pe1)))',
    'var hard3 = "FN~__main\\nCN~t1~I~42\\nST~x~t1\\nPR~x\\nEN\\n"',
    'var pe3 = codegen_main(hard3)',
    'print("hard3 pe len " + to_str(len(pe3)))',
    'lex(src)',
    'var nir2 = parse_program()',
    'print("nir2 len " + to_str(len(nir2)))',
    'print("NIR2START")',
    'print(nir2)',
    'print("NIR2END")',
    'var pe2 = codegen_main(nir2)',
    'print("parse pe len " + to_str(len(pe2)))',
    'filewritebytes("' + os.path.join(HERE, "d_pe1.exe").replace("\\", "/") + '", pe1)',
    'filewritebytes("' + os.path.join(HERE, "d_pe3.exe").replace("\\", "/") + '", pe3)',
    'filewritebytes("' + os.path.join(HERE, "d_pe2.exe").replace("\\", "/") + '", pe2)',
])
parts.append(driver)
data = build_exe_from_source("\n".join(parts), "diag.impor")
open(os.path.join(HERE, "diag_nir.exe"), "wb").write(data)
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
