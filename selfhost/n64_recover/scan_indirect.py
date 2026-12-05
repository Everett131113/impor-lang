# -*- coding: utf-8 -*-
"""扫描 gen2 中间接 call/jmp（FF /2 call、FF /4 jmp），列出 RVA。"""
import sys
from capstone import Cs, CS_ARCH_X86, CS_MODE_64
from capstone.x86 import X86_OP_MEM, X86_REG_RIP
import pe_util

path = sys.argv[1]
data = open(path, "rb").read()
pe, opt, entry, base, sections = pe_util.parse(data)

md = Cs(CS_ARCH_X86, CS_MODE_64)
md.detail = True

for (sname, rva, vsize, raw_ptr, raw_size) in sections:
    if sname != ".text":
        continue
    chunk = data[raw_ptr:raw_ptr + raw_size]
    for ins in md.disasm(chunk, base + rva):
        if ins.mnemonic not in ("call", "jmp"):
            continue
        # 直接调用无内存操作数；间接调用必有一个内存/寄存器目标
        has_mem = False
        mem_rip = False
        for o in ins.operands:
            if o.type == X86_OP_MEM:
                has_mem = True
                if o.mem.base == X86_REG_RIP:
                    mem_rip = True
        if has_mem and not mem_rip:
            print("rva 0x%x: %s %s" % (ins.address - base, ins.mnemonic, ins.op_str))
        # 寄存器间接：call rax 这类，capstone 用 reg 且非 rip，但直接 call 也报 reg，
        # 故额外用首字节区分：FF 才是间接
        if ins.bytes and ins.bytes[0] == 0xFF:
            print("rva 0x%x: %s %s  [FF]" % (ins.address - base, ins.mnemonic, ins.op_str))
