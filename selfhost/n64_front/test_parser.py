# -*- coding: utf-8 -*-
"""编译 lexer+parser，对核心用例 lex->parse，输出 NIR 核对。"""
import os
import sys

ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "selfhost", "n64_recover"))
from impor.native64 import build_exe_from_source
from impor.memloader import load_pe, capture_run
import pe_util

lexer = open(os.path.join(HERE, "n64_lexer.impor"), encoding="utf-8").read()
parser = open(os.path.join(HERE, "n64_parser.impor"), encoding="utf-8").read()

# 核心用例（独立文件）
prog_cases = {
    "p1": 'var x = 42\nprint(x)',
    "p2": 'var x = 10\nif x >= 3 {\n  print(x)\n} else {\n  print(0)\n}',
    "p3": 'def add(a, b) {\n  return a + b\n}\nvar r = add(10, 20)\nprint(r)',
    "p4": 'var i = 1\nvar s = 0\nwhile i <= 5 {\n  set s = s + i\n  set i = i + 1\n}\nprint(s)',
}
pdir = os.path.join(HERE, "parse_cases")
os.makedirs(pdir, exist_ok=True)
names = []
for nm, txt in prog_cases.items():
    open(os.path.join(pdir, nm + ".impor"), "w", encoding="utf-8",
         newline="").write(txt)
    names.append(nm)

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
dir_lit = impor_str(pdir.replace("\\", "/"))

driver = "\n".join([
    'var names = ' + names_lit,
    'var base = ' + dir_lit,
    'var ni = 0',
    'while ni < len(names) {',
    '  var path = base + "/" + names[ni] + ".impor"',
    '  var src = fileread(path)',
    '  lex(src)',
    '  var nir = parse_program()',
    '  print("==== " + names[ni])',
    '  print(nir)',
    '  set ni = ni + 1',
    '}',
])
merged = lexer + "\n" + parser + "\n" + driver
open(os.path.join(HERE, "parse_merged.impor"), "w", encoding="utf-8").write(merged)
data = build_exe_from_source(merged, "parse_test.impor")
open(os.path.join(HERE, "parse_test.exe"), "wb").write(data)
base_mem, size = load_pe(data)
pe, opt, entry, image_base, sections = pe_util.parse(data)
# 动态找 main/init
rc, out = capture_run(base_mem, entry)
open(os.path.join(HERE, "parse_out.txt"), "wb").write(out)
print("rc", rc, "bytes", len(out))
