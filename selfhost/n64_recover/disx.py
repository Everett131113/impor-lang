# -*- coding: utf-8 -*-
"""capstone 反汇编工具：按 RVA 或文件偏移反汇编。"""
import sys
from capstone import Cs, CS_ARCH_X86, CS_MODE_64
import pe_util


def dis(data, rva_start, count=60, stop_at_ret=False):
    pe, opt, entry, base, sections = pe_util.parse(data)
    off = pe_util.rva_to_off(sections, rva_start)
    md = Cs(CS_ARCH_X86, CS_MODE_64)
    md.detail = True
    n = 0
    for ins in md.disasm(data[off:], base + rva_start):
        print("0x%x (rva 0x%x): %s %s" % (ins.address, ins.address - base, ins.mnemonic, ins.op_str))
        n += 1
        if n >= count:
            break
        if stop_at_ret and ins.mnemonic in ("ret", "int3") and n > 1:
            break


if __name__ == "__main__":
    path = sys.argv[1]
    rva = int(sys.argv[2], 0)
    count = int(sys.argv[3]) if len(sys.argv) > 3 else 60
    data = open(path, "rb").read()
    dis(data, rva, count)
