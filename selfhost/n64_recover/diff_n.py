import difflib
def norm(p):
    t = open(p, encoding="utf-8").read().replace("\r\n","\n").split("\n")
    return [l for l in t if "print(" not in l.strip()]
a = norm(r"C:\impor_diag\merged_ref.impor")
b = norm(r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\merged_all.impor")
d = list(difflib.unified_diff(a, b, "ref", "clean", lineterm="", n=1))
print("\n".join(d))
