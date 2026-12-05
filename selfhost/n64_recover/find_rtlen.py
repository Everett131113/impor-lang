# -*- coding: utf-8 -*-
import sys
import pe_util
from capstone import Cs, CS_ARCH_X86, CS_MODE_64

path = sys.argv[1]
data = open(path, "rb").read()
pe, opt, entry, base, sections = pe_util.parse(data)

# rt_len 特征：push rbp; mov rbp,rsp; sub rsp,48; mov [rbp-8],rcx; mov r10,rcx; sub r10,8; mov r11,[r10]
sig = bytes([0x55, 0x48,0x89,0xe5, 0x48,0x83,0xec,0x30,
             0x48,0x89,0x4d,0xf8, 0x49,0x89,0xca, 0x49,0x83,0xea,0x08,
             0x4d,0x8b,0x1a])

# 只在可执行段找
for (name, rva, vsize, raw_ptr, raw_size) in sections:
    seg = data[raw_ptr:raw_ptr+raw_size]
    start = 0
    while True:
        p = seg.find(sig, start)
        if p < 0:
            break
        found_rva = rva + p
        print("FOUND rtlen at rva 0x%x (section %s)" % (found_rva, name))
        # 反汇编 40 条
        off = pe_util.rva_to_off(sections, found_rva)
        md = Cs(CS_ARCH_X86, CS_MODE_64)
        n = 0
        for ins in md.disasm(data[off:], base + found_rva):
            print("0x%x (rva 0x%x): %s %s" % (ins.address, ins.address-base, ins.mnemonic, ins.op_str))
            n += 1
            if n >= 42:
                break
        start = p + 1
