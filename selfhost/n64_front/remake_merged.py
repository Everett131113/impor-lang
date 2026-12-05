import os
ROOT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
HERE = os.path.join(ROOT, "selfhost", "n64_front")
n64c = os.path.join(ROOT, "selfhost", "n64c")
order = [
    os.path.join(n64c, "n64c_asm.impor"),
    os.path.join(n64c, "n64c_pe.impor"),
    os.path.join(n64c, "n64c_codegen.impor"),
    os.path.join(HERE, "n64_lexer.impor"),
    os.path.join(HERE, "n64_parser.impor"),
    os.path.join(HERE, "n64_main.impor"),
]
merged = "\n".join(open(p, encoding="utf-8").read() for p in order)
out = os.path.join(HERE, "merged_all.impor")
open(out, "w", encoding="utf-8").write(merged)
print("merged_all bytes", len(merged), "lines", merged.count(chr(10))+1)