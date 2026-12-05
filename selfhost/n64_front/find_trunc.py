import sys, os
ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
sys.path.insert(0, ROOT)
from impor.interpreter import parse_source
from impor.ir import lower_ast
src = open(os.path.join(ROOT, "selfhost", "n64_front", "merged_all.impor"), encoding="utf-8").read()
mod = parse_source(src, "merged_all.impor")
nir = lower_ast(mod)
for i, line in enumerate(nir.splitlines()):
    if "trunc" in line:
        print(i, line)