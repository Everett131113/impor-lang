# -*- coding: utf-8 -*-
"""编译 lexer，对独立 .impor 文件逐个 fileread->lex，结果写文件核对。"""
import os
import sys

ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "selfhost", "n64_recover"))
from impor.native64 import build_exe_from_source
from impor.memloader import load_pe, capture_run
import pe_util

cases = {
    "c1": 'var x = 42',
    "c2": 'if x >= 3 && y != 0 { print(x) }',
    "c3": 'var s = "a\\nb~c"',
    "c4": 'def add(a, b) { return a + b }',
    "c5": 'while i <= 10 { set i = i + 1 }',
    "c6": 'var lst = [1, 2, 3]',
    "c7": 'var d = {"k": 5}',
    "c8": 'x += 5',
}
case_dir = os.path.join(HERE, "lex_cases")
os.makedirs(case_dir, exist_ok=True)
names = []
for nm, txt in cases.items():
    p = os.path.join(case_dir, nm + ".impor")
    open(p, "w", encoding="utf-8", newline="").write(txt)
    names.append(nm)

def impor_str(s):
    out = '"'
    for ch in s:
        if ch == '\\':
            out += '\\\\'
        elif ch == '"':
            out += '\\"'
        elif ch == '/':
            out += '/'
        else:
            out += ch
    return out + '"'

names_lit = "[" + ", ".join(impor_str(n) for n in names) + "]"
dir_lit = impor_str(case_dir.replace("\\", "/"))

lexer = open(os.path.join(HERE, "n64_lexer.impor"), encoding="utf-8").read()
lines = [
    'var names = ' + names_lit,
    'var base = ' + dir_lit,
    'var ni = 0',
    'while ni < len(names) {',
    '  var path = base + "/" + names[ni] + ".impor"',
    '  var src = fileread(path)',
    '  print("CASE " + names[ni])',
    '  var toks = lex(src)',
    '  var ti = 0',
    '  while ti < len(toks) {',
    '    print("  " + toks[ti])',
    '    set ti = ti + 1',
    '  }',
    '  set ni = ni + 1',
    '}',
]
driver = "\n".join(lines)
merged = lexer + "\n" + driver
data = build_exe_from_source(merged, "lex_test.impor")
open(os.path.join(HERE, "lex_test.exe"), "wb").write(data)
base_mem, size = load_pe(data)
pe, opt, entry, image_base, sections = pe_util.parse(data)
rc, out = capture_run(base_mem, entry)
open(os.path.join(HERE, "lex_out.txt"), "wb").write(out)
print("rc", rc, "bytes", len(out))
