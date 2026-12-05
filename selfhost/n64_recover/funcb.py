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
# 找 0x18d6d 之前最近的函数入口：push rbp(0x55) 且前一条是 ret(0xc3)
idx = max(i for i,x in enumerate(insns) if x.address <= 0x18d6d)
for j in range(idx, 0, -1):
    a = insns[j]
    if a.mnemonic == "push" and a.op_str == "rbp":
        # 前一条是否 ret
        if j>0 and insns[j-1].mnemonic == "ret":
            print("func start", hex(a.address))
            break
# 列出该函数内所有 call 目标
start = a.address
for x in insns:
    if start <= x.address <= 0x18d6d and x.mnemonic == "call":
        print("call at", hex(x.address), "->", x.op_str)