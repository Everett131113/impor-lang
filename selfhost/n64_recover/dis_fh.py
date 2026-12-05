import sys
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_recover")
import pe_util
from capstone import Cs, CS_ARCH_X86, CS_MODE_64
gen2 = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\n64c_gen2.exe"
data = open(gen2,"rb").read()
pe, opt, entry, base0, sections = pe_util.parse(data)
md = Cs(CS_ARCH_X86, CS_MODE_64)
def dr(a,b):
    off = pe_util.rva_to_off(sections, a)
    for ins in md.disasm(data[off:off+(b-a)], a):
        print(hex(ins.address), ins.mnemonic, ins.op_str)
dr(0x1c59e, 0x1c700)