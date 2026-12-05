# -*- coding: utf-8 -*-
"""扫描函数入口（push rbp 55; mov rbp,rsp 48 89 E5），建立函数表。"""
import sys
import pe_util

data = open(sys.argv[1], "rb").read()
pe, opt, entry, base, sections = pe_util.parse(data)
for name, srva, vsize, raw_ptr, raw_size in sections:
    if name != ".text":
        continue
    funcs = []
    i = 0
    while i < raw_size - 3:
        if data[raw_ptr + i] == 0x55 and data[raw_ptr + i + 1] == 0x48 and data[raw_ptr + i + 2] == 0x89 and data[raw_ptr + i + 3] == 0xE5:
            funcs.append(srva + i)
        i += 1
    for f in funcs:
        print(hex(f))
