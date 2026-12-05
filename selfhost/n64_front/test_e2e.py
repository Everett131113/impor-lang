# -*- coding: utf-8 -*-
"""全链路：lexer+parser+旧三件套，对用例 lex->parse->codegen 出 PE 并运行。"""
import os
import sys

ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "selfhost", "n64_recover"))
from impor.native64 import build_exe_from_source
from impor.memloader import load_pe, capture_run
import pe_util

# 读各部件
def rd(p):
    return open(p, encoding="utf-8").read()

lexer = rd(os.path.join(HERE, "n64_lexer.impor"))
parser = rd(os.path.join(HERE, "n64_parser.impor"))
n64c = os.path.join(ROOT, "selfhost", "n64c")
asm = rd(os.path.join(n64c, "n64c_asm.impor"))
pe = rd(os.path.join(n64c, "n64c_pe.impor"))
codegen = rd(os.path.join(n64c, "n64c_codegen.impor"))

prog_cases = {
    "e1": ('var x = 42\nprint(x)', "42"),
    "e2": ('var x = 10\nif x >= 3 {\n  print(x)\n} else {\n  print(0)\n}', "10"),
    "e3": ('def add(a, b) {\n  return a + b\n}\nvar r = add(10, 20)\nprint(r)', "30"),
    "e4": ('var i = 1\nvar s = 0\nwhile i <= 5 {\n  set s = s + i\n  set i = i + 1\n}\nprint(s)', "15"),
}
pdir = os.path.join(HERE, "e2e_cases")
os.makedirs(pdir, exist_ok=True)
names = []
expects = {}
for nm, (txt, exp) in prog_cases.items():
    open(os.path.join(pdir, nm + ".impor"), "w", encoding="utf-8",
         newline="").write(txt)
    names.append(nm)
    expects[nm] = exp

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

names_lit = "[" + ", ".join(impor_str(n) for n in names) + "]"
src_dir = impor_str(pdir.replace("\\", "/"))
out_dir = impor_str(os.path.join(HERE, "e2e_out").replace("\\", "/"))
os.makedirs(os.path.join(HERE, "e2e_out"), exist_ok=True)

driver = "\n".join([
    'var names = ' + names_lit,
    'var sdir = ' + src_dir,
    'var odir = ' + out_dir,
    'var ni = 0',
    'while ni < len(names) {',
    '  var src = fileread(sdir + "/" + names[ni] + ".impor")',
    '  lex(src)',
    '  var nir = parse_program()',
    '  var pebytes = codegen_main(nir)',
    '  filewritebytes(odir + "/" + names[ni] + ".exe", pebytes)',
    '  set ni = ni + 1',
    '}',
])
merged = "\n".join([asm, pe, codegen, lexer, parser, driver])
data = build_exe_from_source(merged, "e2e.impor")
open(os.path.join(HERE, "e2e_driver.exe"), "wb").write(data)
base_mem, size = load_pe(data)
pe0, opt, entry, image_base, sections = pe_util.parse(data)
import struct
off = pe_util.rva_to_off(sections, entry)
calls = []
i = 0
while i < 40:
    if data[off + i] == 0xE8:
        rel = struct.unpack_from("<i", data, off + i + 1)[0]
        calls.append(entry + i + 5 + rel)
    i += 1
rc, out = capture_run(base_mem, calls[1], init_rva=calls[0])
print("driver rc", rc, "log", out)
# 运行每个产出 PE
for nm in names:
    p = os.path.join(HERE, "e2e_out", nm + ".exe")
    d = open(p, "rb").read()
    b2, s2 = load_pe(d)
    pe2, opt2, e2, ib2, sec2 = pe_util.parse(d)
    # bump 程序：__start 内 call main 后 ExitProcess，找 main（第一个 call）
    o2 = pe_util.rva_to_off(sec2, e2)
    c2 = []
    j = 0
    while j < 30:
        if d[o2 + j] == 0xE8:
            rel = struct.unpack_from("<i", d, o2 + j + 1)[0]
            c2.append(e2 + j + 5 + rel)
        j += 1
    rc2, out2 = capture_run(b2, c2[0])
    print(nm, "expect", expects[nm], "got", out2.decode().strip(),
          "PASS" if out2.decode().strip() == expects[nm] else "FAIL")
