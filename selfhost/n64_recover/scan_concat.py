# -*- coding: utf-8 -*-
import sys
import pe_util
from capstone import Cs, CS_ARCH_X86, CS_MODE_64

path = sys.argv[1]
data = open(path, "rb").read()
pe, opt, entry, base, sections = pe_util.parse(data)

sig = bytes([0x55, 0x48, 0x89, 0xe5, 0x56, 0x57,
             0x48, 0x83, 0xec, 0x40,
             0x48, 0x89, 0x4d, 0xf8,
             0x48, 0x89, 0x55, 0xf0])

for (name, rva, vsize, raw_ptr, raw_size) in sections:
    if name != ".text":
        continue
    seg = data[raw_ptr:raw_ptr+raw_size]
    p = seg.find(sig)
    if p < 0:
        print("not found in", name)
        continue
    found_rva = rva + p
    print("FOUND rt_str_concat at rva 0x%x" % found_rva)
    off = pe_util.rva_to_off(sections, found_rva)
    md = Cs(CS_ARCH_X86, CS_MODE_64)
    n = 0
    for ins in md.disasm(data[off:], base + found_rva):
        print("0x%x: %s %s" % (ins.address-base, ins.mnemonic, ins.op_str))
        n += 1
        if n >= 45:
            break
