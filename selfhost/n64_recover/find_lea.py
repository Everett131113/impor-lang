# -*- coding: utf-8 -*-
"""找 lea reg,[rip+disp] 引用目标 RVA 的位置（含 7 字节 REX.W lea）。"""
import struct
import sys
import pe_util

data = open(sys.argv[1], "rb").read()
target_rva = int(sys.argv[2], 0)
pe, opt, entry, base, sections = pe_util.parse(data)
for name, srva, vsize, raw_ptr, raw_size in sections:
    if name != ".text":
        continue
    i = 0
    while i < raw_size - 7:
        # 48 8D /r 或 4C 8D /r，modrm mod=00 rm=101 (rip relative)
        if data[raw_ptr + i] in (0x48, 0x4C) and data[raw_ptr + i + 1] == 0x8D:
            modrm = data[raw_ptr + i + 2]
            if (modrm & 0xC7) == 0x05:
                disp = struct.unpack_from("<i", data, raw_ptr + i + 3)[0]
                ins_rva = srva + i
                tgt = ins_rva + 7 + disp
                if tgt == target_rva:
                    print("lea at rva 0x%x" % ins_rva)
                i += 7
                continue
        i += 1
