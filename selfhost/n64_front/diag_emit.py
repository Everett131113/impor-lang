# -*- coding: utf-8 -*-
"""插桩 codegen_main，观察各阶段 g_code 长度。"""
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
asm = rd(os.path.join(n64c, "n64c_asm.impor"))
pe = rd(os.path.join(n64c, "n64c_pe.impor"))
codegen = rd(os.path.join(n64c, "n64c_codegen.impor"))

# 在发射循环插桩
old = '''        fn_emit_header(b["name"], b["params"])
        var ri = 0
        while ri < len(b["rows"]) {
            emit_row(b["name"], b["rows"][ri])
            set ri = ri + 1
        }
        fn_emit_footer(b["name"])'''
new = '''        fn_emit_header(b["name"], b["params"])
        print("after header here=" + to_str(here()))
        var ri = 0
        while ri < len(b["rows"]) {
            print("before row " + to_str(ri) + " here=" + to_str(here()))
            emit_row(b["name"], b["rows"][ri])
            print("after row " + to_str(ri) + " here=" + to_str(here()))
            set ri = ri + 1
        }
        fn_emit_footer(b["name"])
        print("after footer here=" + to_str(here()))'''
assert old in codegen
codegen_d = codegen.replace(old, new)

driver = '''var hard = "FN~__main\\nCN~a~I~42\\nPR~a\\nEN\\n"
var ignored = codegen_main(hard)
print("done")'''
merged = "\n".join([asm, pe, codegen_d, driver])
data = build_exe_from_source(merged, "d.impor")
base, size = load_pe(data)
pe0, opt, entry, ib, secs = pe_util.parse(data)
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
