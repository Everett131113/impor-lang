import difflib, re
a = open(r"C:\impor_diag\merged_ref.impor", encoding="utf-8").read().replace("\r\n","\n").split("\n")
b = open(r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\merged_all.impor", encoding="utf-8").read().replace("\r\n","\n").split("\n")
added = []; removed = []
for line in difflib.unified_diff(a, b, lineterm="", n=0):
    if line.startswith("+++") or line.startswith("---") or line.startswith("@@"):
        continue
    if line.startswith("+"): added.append(line[1:])
    elif line.startswith("-"): removed.append(line[1:])
print("removed", len(removed), "added", len(added))
print("--- non-print removed lines ---")
for line in removed:
    s = line.strip()
    if not s.startswith("print("):
        print(repr(line))
print("--- added lines ---")
for line in added: print(repr(line))
