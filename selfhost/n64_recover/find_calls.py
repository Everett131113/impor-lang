# -*- coding: utf-8 -*-
"""找出所有直接 call 目标函数（E8 rel32）的调用点。"""
import struct
import sys
import pe_util

data = open(sys.argv[1], "rb").read()
target_rva = int(sys.argv[2], 0)
pe, opt, entry, base, sections = pe_util.parse(data)
text = None
for name, srva, vsize, raw_ptr, raw_size in sections:
    if name == ".text":
        text = (srva, raw_ptr, raw_size)
srva, raw_ptr, raw_size = text
i = 0
while i < raw_size - 5:
    if data[raw_ptr + i] == 0xE8:
        rel = struct.unpack_from("<i", data, raw_ptr + i + 1)[0]
        call_rva = srva + i
        tgt = call_rva + 5 + rel
        if tgt == target_rva:
            print("call at rva 0x%x" % call_rva)
    i += 1
