# -*- coding: utf-8 -*-
"""hook CreateFileA 记录 gen2 实际打开的路径，并转发真实调用。"""
import ctypes
import os
import struct
import sys

sys.path.insert(0, r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0")
from impor.memloader import load_pe
import pe_util
from gen2_veh2 import find_iat_slot_rva

k32 = ctypes.windll.kernel32
HERE = os.path.dirname(os.path.abspath(__file__))
FRONT = os.path.join(os.path.dirname(HERE), "n64_front")

gen2_path = os.path.join(FRONT, "n64c_gen2.exe")
data = open(gen2_path, "rb").read()
pe, opt, entry, base0, sections = pe_util.parse(data)
base, image_size = load_pe(data)
print("gen2 loaded at", hex(base), "entry rva", hex(entry))

# 真实 CreateFileA 地址
real_create = k32.CreateFileA
real_create.restype = ctypes.c_void_p
real_create.argtypes = [ctypes.c_char_p, ctypes.c_ulong, ctypes.c_ulong,
                       ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
                       ctypes.c_void_p]

CFA = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_char_p, ctypes.c_ulong,
                       ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                       ctypes.c_ulong, ctypes.c_void_p)


def my_create(name, access, share, sa, disp, flags, tmpl):
    try:
        print("CREATE name=%r access=%s disp=%s" % (name, access, disp))
    except Exception as e:  # noqa
        print("create log err", e)
    return real_create(name, access, share, sa, disp, flags, tmpl)


cf = CFA(my_create)
globals()["_cf"] = cf

# 可执行桩 ret，用于 hook ExitProcess
stub = k32.VirtualAlloc(None, 64, 0x3000, 0x40)
ctypes.memmove(stub, b"\xc3", 1)

ep_slot = find_iat_slot_rva(data, "ExitProcess")
struct.pack_into("<Q", (ctypes.c_char * 8).from_address(base + ep_slot),
                 0, stub)

cf_slot = find_iat_slot_rva(data, "CreateFileA")
struct.pack_into("<Q", (ctypes.c_char * 8).from_address(base + cf_slot),
                 0, ctypes.cast(cf, ctypes.c_void_p).value)

# 用真实命令行：直接给一个存在的文件路径，通过 GetCommandLineA 注入
diag_dir = r"C:\impor_diag"
src = os.path.join(diag_dir, "t0.impor")
out = os.path.join(diag_dir, "t0_vf.exe")
cmd = 'n64c.exe "%s" "%s"' % (src, out)
abuf = ctypes.create_string_buffer(cmd.encode("ascii"))
globals()["_abuf"] = abuf
GETCMD = ctypes.CFUNCTYPE(ctypes.c_char_p)
gcb = GETCMD(lambda: ctypes.cast(abuf, ctypes.c_char_p).value)
globals()["_gcb"] = gcb
gc_slot = find_iat_slot_rva(data, "GetCommandLineA")
struct.pack_into("<Q", (ctypes.c_char * 8).from_address(base + gc_slot),
                 0, ctypes.cast(gcb, ctypes.c_void_p).value)

rc = ctypes.cast(base + entry, ctypes.CFUNCTYPE(ctypes.c_int64))()
print("entry returned", rc)
print("out exists:", os.path.exists(out))
