# -*- coding: utf-8 -*-
"""扫描 .text 内所有 push rbp; mov rbp,rsp (55 48 89 e5) 函数入口 RVA。"""
import sys
import pe_util

path = sys.argv[1]
data = open(path, "rb").read()
pe, opt, entry, base, sections = pe_util.parse(data)
for name, rva, vsize, raw_ptr, raw_size in sections:
    if name.strip("\x00") != ".text":
        continue
    blob = data[raw_ptr:raw_ptr + raw_size]
    i = 0
    n = len(blob)
    while i < n - 4:
        if blob[i] == 0x55 and blob[i + 1] == 0x48 and blob[i + 2] == 0x89 and blob[i + 3] == 0xe5:
            print("fn entry rva 0x%x" % (rva + i))
            i += 4
        else:
            i += 1
