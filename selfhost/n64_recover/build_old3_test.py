# -*- coding: utf-8 -*-
"""用当前工具链编译旧三件套+文件驱动，memloader 跑通 NIR->PE。"""
import os
import sys

ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
sys.path.insert(0, ROOT)
from impor.native64 import build_exe_from_source
from impor.memloader import load_pe, capture_run
import pe_util

HERE = os.path.dirname(os.path.abspath(__file__))
n64c = os.path.join(ROOT, "selfhost", "n64c")
parts = []
for n in ("n64c_asm.impor", "n64c_pe.impor", "n64c_codegen.impor"):
    parts.append(open(os.path.join(n64c, n), encoding="utf-8").read())

# 最小 NIR：常量 42，print
nir = "FN~__main\nCN~a~I~42\nPR~a\nEN\n"
nir_path = os.path.join(HERE, "min42.nir")
open(nir_path, "w", encoding="utf-8", newline="").write(nir)
got_path = os.path.join(HERE, "min42_got.exe")
if os.path.exists(got_path):
    os.remove(got_path)

driver = (
    'var nir = fileread("%s")\n'
    'var pe = codegen_main(nir)\n'
    'filewritebytes("%s", pe)\n'
) % (nir_path.replace("\\", "/"), got_path.replace("\\", "/"))
merged = "\n".join(parts) + "\n" + driver
data = build_exe_from_source(merged, "old3.impor")
open(os.path.join(HERE, "old3_driver.exe"), "wb").write(data)
base, size = load_pe(data)
pe, opt, entry, image_base, sections = pe_util.parse(data)
# 找 main 和 init
rc, out = capture_run(base, entry)
print("rc", rc, "stdout", out)
print("got exists:", os.path.exists(got_path),
      "size", os.path.getsize(got_path) if os.path.exists(got_path) else "-")
