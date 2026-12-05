# -*- coding: utf-8 -*-
import sys
import pe_util

data = open(sys.argv[1], "rb").read()
strs = pe_util.ascii_strings(data, 3)
for off, s in strs:
    print(hex(off), repr(s))
