# -*- coding: utf-8 -*-
"""只 hook GetCommandLineA 固定 ASCII 文件，不 hook ExitProcess，挂 VEH 看真实崩溃。"""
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
diag_dir = r"C:\impor_diag"
src = os.path.join(diag_dir, "t0.impor")
out = os.path.join(diag_dir, "t0_real_out.exe")
if os.path.exists(out):
    os.remove(out)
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

# 只 hook GetCommandLineA，不 hook ExitProcess
cmd = 'n64c.exe "%s" "%s"' % (src, out)
abuf = ctypes.create_string_buffer(cmd.encode("ascii"))
globals()["_abuf"] = abuf
GETCMD = ctypes.CFUNCTYPE(ctypes.c_char_p)
gcb = GETCMD(lambda: ctypes.cast(abuf, ctypes.c_char_p).value)
globals()["_gcb"] = gcb
gc_slot = find_iat_slot_rva(data, "GetCommandLineA")
struct.pack_into("<Q", (ctypes.c_char * 8).from_address(base + gc_slot),
                 0, ctypes.cast(gcb, ctypes.c_void_p).value)

try:
    rc = ctypes.cast(base + entry, ctypes.CFUNCTYPE(ctypes.c_int64))()
    print("entry returned", rc)
except OSError as e:
    print("call raised:", e)
print("out exists:", os.path.exists(out))
