# -*- coding: utf-8 -*-
import sys, os, subprocess
root = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
sys.path.insert(0, root)
from impor.native64 import build_exe_from_source

# 覆盖 list/dict/字符串/算术/控制流 的小程序
src = '''
var total = 0
var xs = [1, 2, 3, 4]
for x in xs {
    set total = total + x
}
var m = {"k": total, "s": "ok"}
var got = m["k"]
print(got)
print(len(xs))
'''
exe = os.path.join(os.environ["TEMP"], "sanity_n64.exe")
open(exe, "wb").write(build_exe_from_source(src, "sanity.impor"))
r = subprocess.run([exe], capture_output=True)
open(os.path.join(os.environ["TEMP"], "sanity_out.txt"), "wb").write(
    b"rc=" + str(r.returncode).encode() + b"\n" + r.stdout + r.stderr)
print("done rc", r.returncode)
