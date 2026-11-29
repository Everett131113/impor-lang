# 探针：定位 impor_bind_ipc.dll 在 UTF-8 写入时是挂起还是崩溃
import ctypes
import ctypes.wintypes as wt
import faulthandler
import os
import sys
import threading
import time

faulthandler.enable()
faulthandler.dump_traceback_later(6, repeat=True)

HERE = os.path.dirname(os.path.abspath(__file__))
DLL = os.path.join(HERE, "impor_bind_ipc.dll")

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateNamedPipeW.restype = wt.HANDLE
k32.CreateNamedPipeW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.DWORD,
                                wt.DWORD, wt.DWORD, wt.DWORD, wt.LPVOID]
k32.ConnectNamedPipe.argtypes = [wt.HANDLE, wt.LPVOID]
k32.ReadFile.argtypes = [wt.HANDLE, wt.LPVOID, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.LPVOID]
k32.WriteFile.argtypes = [wt.HANDLE, wt.LPVOID, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.LPVOID]

PIPE_ACCESS_DUPLEX = 3
PIPE_TYPE_BYTE = 0
PIPE_READMODE_BYTE = 0
PIPE_WAIT = 0

name = r"\\.\pipe\impor_ipc_probe_%d" % os.getpid()
ready = threading.Event()


def serve():
    h = k32.CreateNamedPipeW(name, PIPE_ACCESS_DUPLEX, PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT,
                             1, 65536, 65536, 0, None)
    print("server: pipe created", h, flush=True)
    ready.set()
    k32.ConnectNamedPipe(h, None)
    print("server: connected", flush=True)
    buf = b""
    while True:
        tmp = ctypes.create_string_buffer(4096)
        n = wt.DWORD(0)
        if not k32.ReadFile(h, tmp, 4096, ctypes.byref(n), None):
            print("server: read fail", ctypes.get_last_error(), flush=True)
            break
        if n.value == 0:
            print("server: eof", flush=True)
            break
        buf += tmp.raw[: n.value]
        print("server: got", len(buf), buf, flush=True)
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            reply = ("ok:" + line.decode("utf-8", "replace")).encode("utf-8") + b"\n"
            out = wt.DWORD(0)
            ok = k32.WriteFile(h, ctypes.create_string_buffer(reply), len(reply), ctypes.byref(out), None)
            print("server: reply", ok, out.value, reply, flush=True)
    print("server: done", flush=True)


threading.Thread(target=serve, daemon=True).start()
ready.wait(3)

lib = ctypes.WinDLL(DLL)
lib.impor_ipc_open.restype = ctypes.c_int
lib.impor_ipc_open.argtypes = [ctypes.c_char_p, ctypes.c_int]
lib.impor_ipc_write_line.restype = ctypes.c_int
lib.impor_ipc_write_line.argtypes = [ctypes.c_int, ctypes.c_char_p]
lib.impor_ipc_poll.restype = ctypes.c_int
lib.impor_ipc_poll.argtypes = [ctypes.c_int, ctypes.c_int]
lib.impor_ipc_line.restype = ctypes.c_char_p
lib.impor_ipc_line.argtypes = [ctypes.c_int]
lib.impor_ipc_last_error.restype = ctypes.c_char_p

print("step1 open", flush=True)
pid = lib.impor_ipc_open(name.encode(), 3000)
print("step1 ok id=", pid, flush=True)

print("step2 write ascii", flush=True)
print("step2 ret", lib.impor_ipc_write_line(pid, b"hello"), flush=True)

print("step3 poll", flush=True)
print("step3 ret", lib.impor_ipc_poll(pid, 2000), flush=True)
print("step3 line", lib.impor_ipc_line(pid), flush=True)

print("step4 write utf8", flush=True)
print("step4 ret", lib.impor_ipc_write_line(pid, "中文测试".encode("utf-8")), flush=True)

print("step5 poll", flush=True)
print("step5 ret", lib.impor_ipc_poll(pid, 2000), flush=True)
print("step5 line", lib.impor_ipc_line(pid), flush=True)

print("all done", flush=True)
time.sleep(0.5)
os._exit(0)
