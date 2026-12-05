# -*- coding: utf-8 -*-
"""检查字符串字面量中的 \n 是否为真实换行，以及 split 结果。"""
import os
import sys

ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "selfhost", "n64_recover"))
from impor.native64 import build_exe_from_source
from impor.memloader import load_pe, capture_run
import pe_util

n64c = os.path.join(ROOT, "selfhost", "n64c")
def rd(p):
    return open(p, encoding="utf-8").read()
parts = [rd(os.path.join(n64c, x)) for x in
         ("n64c_asm.impor", "n64c_pe.impor", "n64c_codegen.impor")]

driver = "\n".join([
    'var hard = "FN~__main\\nCN~a~I~42\\nPR~a\\nEN\\n"',
    'var p = index_from(hard, "\\n", 0)',
    'print("first newline at " + to_str(p))',
    'var lines = split_by(hard, "\\n")',
    'print("line count " + to_str(len(lines)))',
    'var li = 0',
    'while li < len(lines) {',
    '  print("line" + to_str(li) + ": <" + lines[li] + ">")',
    '  set li = li + 1',
    '}',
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
