# -*- coding: utf-8 -*-
import sys
import pe_util

path = sys.argv[1]
needle = sys.argv[2].encode()
data = open(path, "rb").read()
pe, opt, entry, base, sections = pe_util.parse(data)

for (name, rva, vsize, raw_ptr, raw_size) in sections:
    seg = data[raw_ptr:raw_ptr+raw_size]
    start = 0
    while True:
        p = seg.find(needle, start)
        if p < 0:
            break
        obj_rva = rva + p
        # 头在 obj-16
        hdr_off = raw_ptr + p - 16
        hdr = data[hdr_off:hdr_off+16]
        size_field = int.from_bytes(hdr[0:8], "little")
        tag_field = int.from_bytes(hdr[8:16], "little")
        print("section=%s obj_rva=0x%x  hdr_size=%d hdr_tag=%d  raw_after=%r" %
              (name, obj_rva, size_field, tag_field, data[hdr_off+16:hdr_off+24]))
        start = p + 1
