import sys
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_recover")
import pe_util
from capstone import *
data = open(r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\n64c_gen2.exe","rb").read()
pe, opt, entry, base, sections = pe_util.parse(data)
text_off = pe_util.rva_to_off(sections, 0x1000)
text = data[text_off: text_off+0x19000]
md = Cs(CS_ARCH_X86, CS_MODE_64)
md.detail = True
# 反汇编 0x1300..0x1380
print("=== disasm around 0x1356 ===")
for ins in md.disasm(text, 0x1000):
    if 0x1330 <= ins.address <= 0x1380:
        print(hex(ins.address), ins.mnemonic, ins.op_str)
# 找目标为 0x1356 的 call/e8 jmp/e9 (rel32)
print("=== xrefs to 0x1356 ===")
for ins in md.disasm(text, 0x1000):
    if ins.mnemonic in ("call", "jmp") and ins.bytes and ins.bytes[0] in (0xe8, 0xe9):
        rel = int.from_bytes(ins.bytes[1:5], "little", signed=True)
        tgt = ins.address + ins.size + rel
        if tgt == 0x1356:
            print(hex(ins.address), ins.mnemonic, ins.op_str, "->", hex(tgt))