import sys
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_recover")
import pe_util
from capstone import Cs, CS_ARCH_X86, CS_MODE_64
gen2 = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\n64c_gen2.exe"
data = open(gen2,"rb").read()
pe, opt, entry, base0, sections = pe_util.parse(data)
md = Cs(CS_ARCH_X86, CS_MODE_64)
# 读 fnaddr 建立 rva->name
addrs = {}
for line in open(r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\fnaddr.txt"):
    if "FNADDR" in line:
        import re
        m = re.search(r"fn=(\S+) rva=(\d+)", line)
        addrs[int(m.group(2))] = m.group(1)
ks = sorted(addrs)
def name_at(rva):
    prev = [k for k in ks if k <= rva]
    return addrs[prev[-1]] if prev else "?"
for t in (0x99c2, 0x17739, 0xa08d, 0x9c9c):
    print(hex(t), "->", name_at(t))