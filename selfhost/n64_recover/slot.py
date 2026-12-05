import sys
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_recover")
import pe_util
from capstone import *
data = open(r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\n64c_gen2.exe","rb").read()
pe, opt, entry, base, sections = pe_util.parse(data)
text_off = pe_util.rva_to_off(sections, 0x1000)
text = data[text_off: text_off+0x19000]
md = Cs(CS_ARCH_X86, CS_MODE_64)
insns = list(md.disasm(text, 0x1000))
for x in insns:
    if 0x18755 <= x.address <= 0x18d72 and ("0x368" in x.op_str):
        print(hex(x.address), x.mnemonic, x.op_str)