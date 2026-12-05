import sys
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_recover")
import pe_util
from capstone import Cs, CS_ARCH_X86, CS_MODE_64
gen2 = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\n64c_gen2.exe"
data = open(gen2,"rb").read()
pe, opt, entry, base0, sections = pe_util.parse(data)
md = Cs(CS_ARCH_X86, CS_MODE_64)
name, rva, vsize, raw_ptr, raw_size = sections[0]
off = pe_util.rva_to_off(sections, rva)
hits = []
for ins in md.disasm(data[off:off+vsize], rva):
    if "0x368" in ins.op_str and "rbp" in ins.op_str:
        hits.append((ins.address, ins.mnemonic, ins.op_str))
for h in hits:
    print(hex(h[0]), h[1], h[2])
print("total refs", len(hits))