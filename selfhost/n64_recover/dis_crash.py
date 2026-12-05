import sys, os
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_recover")
import pe_util
from capstone import Cs, CS_ARCH_X86, CS_MODE_64
gen2 = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\n64c_gen2.exe"
data = open(gen2, "rb").read()
pe, opt, entry, base, sections = pe_util.parse(data)
md = Cs(CS_ARCH_X86, CS_MODE_64)
def dis(rva, count, back=0):
    off = pe_util.rva_to_off(sections, rva - back)
    code = data[off: off + (count+back)*15]
    n = 0
    for ins in md.disasm(code, rva - back):
        print(hex(ins.address), ins.mnemonic, ins.op_str)
        n += 1
        if n >= count: break
print("=== around 0x1356 (crash) ===")
dis(0x1356, 8, back=24)
print("=== around 0x1bec0 (caller) ===")
dis(0x1bec0, 12, back=40)