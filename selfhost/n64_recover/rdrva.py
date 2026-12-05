# -*- coding: utf-8 -*-
"""读取指定 RVA 处的 C 字符串或字节。"""
import sys
import pe_util

data = open(sys.argv[1], "rb").read()
pe, opt, entry, base, sections = pe_util.parse(data)
for rva_s in sys.argv[2:]:
    rva = int(rva_s, 0)
    off = pe_util.rva_to_off(sections, rva)
    if off is None:
        print(rva_s, "-> no mapping")
        continue
    end = data.find(b"\x00", off)
    print(rva_s, "->", repr(data[off:end].decode("latin-1", "replace")))
