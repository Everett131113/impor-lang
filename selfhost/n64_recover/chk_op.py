import sys
from capstone import Cs, CS_ARCH_X86, CS_MODE_64
from capstone.x86 import X86_OP_IMM, X86_OP_REG, X86_OP_MEM
import pe_util
data = open(sys.argv[1],"rb").read()
pe, opt, entry, base, sections = pe_util.parse(data)
md = Cs(CS_ARCH_X86, CS_MODE_64); md.detail=True
off = pe_util.rva_to_off(sections, 0x1105)
for ins in md.disasm(data[off:off+16], base+0x1105):
    print(ins.mnemonic, ins.op_str)
    for o in ins.operands:
        print("  type", o.type, "imm/reg/mem", X86_OP_IMM, X86_OP_REG, X86_OP_MEM)
