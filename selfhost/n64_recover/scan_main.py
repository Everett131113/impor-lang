import sys
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_recover")
import pe_util
from capstone import Cs, CS_ARCH_X86, CS_MODE_64
gen2 = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\n64c_gen2.exe"
data = open(gen2,"rb").read()
pe, opt, entry, base0, sections = pe_util.parse(data)
md = Cs(CS_ARCH_X86, CS_MODE_64)
FS = 0x1B5A9
# 反汇编到 entry 之后足够远（__main 是最后函数，用文件节结尾）
name0, rva0, vsize, rp, rs = sections[0]
off = pe_util.rva_to_off(sections, FS)
endoff = pe_util.rva_to_off(sections, rva0+vsize)
for ins in md.disasm(data[off:endoff], FS):
    if "0x368" in ins.op_str and "rbp" in ins.op_str:
        print(hex(ins.address), ins.mnemonic, ins.op_str)