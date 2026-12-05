# -*- coding: utf-8 -*-
"""同进程对比 fileread 与字面量 NIR 的字节，并各自 codegen。"""
import os
import sys

ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
HERE = os.path.dirname(os.path.abspath(__file__))
RECOVER = os.path.join(ROOT, "selfhost", "n64_recover")
sys.path.insert(0, ROOT)
sys.path.insert(0, RECOVER)
from impor.native64 import build_exe_from_source
from impor.memloader import load_pe, capture_run
import pe_util

n64c = os.path.join(ROOT, "selfhost", "n64c")
def rd(p):
    return open(p, encoding="utf-8").read()
parts = [rd(os.path.join(n64c, x)) for x in
         ("n64c_asm.impor", "n64c_pe.impor", "n64c_codegen.impor")]

nir_path = os.path.join(RECOVER, "min42.nir").replace("\\", "/")
out_lit = os.path.join(HERE, "cmp_lit.exe").replace("\\", "/")
out_file = os.path.join(HERE, "cmp_file.exe").replace("\\", "/")

driver = "\n".join([
    'var nf = fileread("' + nir_path + '")',
    'var nl = "FN~__main\\nCN~a~I~42\\nPR~a\\nEN\\n"',
    'print("nf len " + to_str(len(nf)) + " nl len " + to_str(len(nl)))',
    'var ci = 0',
    'var maxl = len(nf)',
    'if len(nl) > maxl { set maxl = len(nl) }',
    'while ci < maxl {',
    '  var cf = -1',
    '  var cl = -1',
    '  if ci < len(nf) { set cf = nf[ci] }',
    '  if ci < len(nl) { set cl = nl[ci] }',
    '  if cf != cl { print("diff at " + to_str(ci) + " file=" + to_str(cf) + " lit=" + to_str(cl)) }',
    '  set ci = ci + 1',
    '}',
    'var pf = codegen_main(nf)',
    'filewritebytes("' + out_file + '", pf)',
    'var pl = codegen_main(nl)',
    'filewritebytes("' + out_lit + '", pl)',
    'print("done")',
])
parts.append(driver)
data = build_exe_from_source("\n".join(parts), "d.impor")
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
