import sys
sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_recover")
import pe_util
from capstone import Cs, CS_ARCH_X86, CS_MODE_64
gen2 = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front\n64c_gen2.exe"
data = open(gen2,"rb").read()
pe, opt, entry, base0, sections = pe_util.parse(data)
md = Cs(CS_ARCH_X86, CS_MODE_64)
FS, FE = 0x1c59e, 0x1d5d0
off = pe_util.rva_to_off(sections, FS)
seen = set()
for ins in md.disasm(data[off:off+(FE-FS)], FS):
    if ins.mnemonic == "lea" and "rip" in ins.op_str:
        # 解析目标 RVA
        try:
            disp = ins.operands[1].mem.disp
            tgt = ins.address + ins.size + disp
            if tgt not in seen:
                seen.add(tgt)
                so = pe_util.rva_to_off(sections, tgt)
                raw = data[so:so+24]
                s = []
                for b in raw:
                    if b == 0: break
                    if 32 <= b < 127: s.append(chr(b))
                    else: s.append(".")
                print(hex(tgt), repr("".join(s)))
        except Exception as e:
            pass