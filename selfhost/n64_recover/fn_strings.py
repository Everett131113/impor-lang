# -*- coding: utf-8 -*-
"""反汇编函数，解析所有 lea rip 引用，读取目标字符串。"""
import struct
import sys
from capstone import Cs, CS_ARCH_X86, CS_MODE_64
import pe_util

data = open(sys.argv[1], "rb").read()
start_rva = int(sys.argv[2], 0)
pe, opt, entry, image_base, sections = pe_util.parse(data)
md = Cs(CS_ARCH_X86, CS_MODE_64)
md.detail = True
off = pe_util.rva_to_off(sections, start_rva)
count = 0
for ins in md.disasm(data[off:], image_base + start_rva):
    if ins.mnemonic == "lea":
        ops = ins.operands
        if len(ops) == 2 and ops[1].type == 3 and ops[1].mem.base == 41:
            tgt_rva = (ins.address - image_base) + ins.size + ops[1].mem.disp
            toff = pe_util.rva_to_off(sections, tgt_rva)
            if toff is not None:
                end = data.find(b"\x00", toff)
                s = data[toff:end].decode("latin-1", "replace")
                print("rva 0x%x -> 0x%x %r" % (ins.address - image_base, tgt_rva, s))
    count += 1
    if ins.mnemonic == "ret" and count > 1:
        break
    if count > 600:
        break
