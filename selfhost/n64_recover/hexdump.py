# -*- coding: utf-8 -*-
import sys
import pe_util

data = open(sys.argv[1], "rb").read()
rva = int(sys.argv[2], 0)
length = int(sys.argv[3], 0)
pe, opt, entry, base, sections = pe_util.parse(data)
off = pe_util.rva_to_off(sections, rva)
chunk = data[off:off + length]
for i in range(0, len(chunk), 16):
    row = chunk[i:i + 16]
    print(hex(rva + i), " ".join("%02x" % b for b in row))
