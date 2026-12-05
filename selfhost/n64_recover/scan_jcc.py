# -*- coding: utf-8 -*-
"""扫描 .text 内所有条件跳转，打印 RVA、mnemonic、目标 RVA、相对距离。"""
import sys
from capstone import Cs, CS_ARCH_X86, CS_MODE_64
import pe_util

path = sys.argv[1]
lo = int(sys.argv[2], 0) if len(sys.argv) > 2 else 0
hi = int(sys.argv[3], 0) if len(sys.argv) > 3 else 1 << 30
data = open(path, "rb").read()
pe, opt, entry, base, sections = pe_util.parse(data)
# 取 .text 段
text_sec = None
for name, rva, vsize, raw_ptr, raw_size in sections:
    if name.strip("\x00") == ".text":
        text_sec = (rva, vsize, raw_ptr, raw_size)
rva0, vsize, raw_ptr, raw_size = text_sec
md = Cs(CS_ARCH_X86, CS_MODE_64)
md.detail = True
for ins in md.disasm(data[raw_ptr:raw_ptr + raw_size], base + rva0):
    rva = ins.address - base
    if rva < lo or rva > hi:
        continue
    if ins.mnemonic.startswith("j") and ins.mnemonic != "jmp":
        # 目标
        try:
            tgt = int(ins.op_str, 16) - base
            delta = tgt - rva
            print("rva 0x%x: %s -> 0x%x  delta %d" % (rva, ins.mnemonic, tgt, delta))
        except ValueError:
            print("rva 0x%x: %s %s" % (rva, ins.mnemonic, ins.op_str))
