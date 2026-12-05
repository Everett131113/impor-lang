# -*- coding: utf-8 -*-
"""最小 VEH：只挂异常记录 + ExitProcess ret，不 hook GetCommandLineA。"""
import ctypes
import os
import struct
import sys

sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0")
from impor.memloader import load_pe
import pe_util
from gen2_veh2 import find_iat_slot_rva, veh_handler, HANDLER, DIAG

k32 = ctypes.windll.kernel32
FRONT = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\selfhost\n64_front"
gen2_path = os.path.join(FRONT, "n64c_gen2.exe")
data = open(gen2_path, "rb").read()
pe, opt, entry, base0, sections = pe_util.parse(data)
base, image_size = load_pe(data)
print("gen2 loaded at", hex(base), "entry rva", hex(entry))

if os.path.exists(DIAG):
    os.remove(DIAG)
hcb = HANDLER(veh_handler)
globals()["_hcb"] = hcb
k32.AddVectoredExceptionHandler.restype = ctypes.c_void_p
k32.AddVectoredExceptionHandler(1, hcb)

stub = k32.VirtualAlloc(None, 64, 0x3000, 0x40)
ctypes.memmove(stub, b"\xc3", 1)
ep_slot = find_iat_slot_rva(data, "ExitProcess")
struct.pack_into("<Q", (ctypes.c_char * 8).from_address(base + ep_slot), 0, stub)

rc = ctypes.cast(base + entry, ctypes.CFUNCTYPE(ctypes.c_int64))()
print("entry returned", rc)
