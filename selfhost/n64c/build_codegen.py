# -*- coding: utf-8 -*-
"""合并 n64c_asm + n64c_pe + n64c_codegen + 驱动，编译成 codegen.exe，
运行它读取 nir 生成 PE，再与期望 PE 对拍。"""
import sys, os, subprocess
t = r"C:\Users\41482\AppData\Local\Temp\n64c"
root = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
sys.path.insert(0, root)
from impor.native64 import build_exe_from_source

def read(n):
    return open(os.path.join(t, n), encoding="utf-8").read()

asm = read("n64c_asm.impor")
pe = read("n64c_pe.impor")
cg = read("n64c_codegen.impor")

def run_case(name):
    drv = (
        'var nir = fileread("%s.nir")\n'
        'var pe = codegen_main(nir)\n'
        'filewritebytes("%s_got.exe", pe)\n'
    ) % (name, name)
    merged = asm + "\n" + pe + "\n" + cg + "\n" + drv
    cgexe = os.path.join(t, "codegen_%s.exe" % name)
    open(cgexe, "wb").write(build_exe_from_source(merged, "codegen.impor"))
    r = subprocess.run([cgexe], cwd=t, capture_output=True)
    print(name, "codegen rc", r.returncode)
    if r.returncode != 0:
        print("  stderr:", r.stderr.decode("utf-8", "replace"))
        return
    got = open(os.path.join(t, name + "_got.exe"), "rb").read()
    exp = open(os.path.join(t, name + ".expected.exe"), "rb").read()
    print("  got", len(got), "exp", len(exp),
          "MATCH" if got == exp else "MISMATCH")
    if got != exp:
        m = min(len(got), len(exp))
        k = 0
        while k < m and got[k] == exp[k]:
            k += 1
        print("  first diff at", k)

for n in ("min42", "full", "strdemo"):
    run_case(n)
