import ctypes, socket, threading, time
P = r"C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\bindings\socket\impor_bind_socket.dll"
dll = ctypes.WinDLL(P)
sig = {
 "impor_socket_listen": ([ctypes.c_char_p, ctypes.c_int], ctypes.c_int),
 "impor_socket_port": ([ctypes.c_int], ctypes.c_int),
 "impor_socket_accept": ([ctypes.c_int, ctypes.c_int], ctypes.c_int),
 "impor_socket_wait": ([ctypes.c_int, ctypes.c_int], ctypes.c_int),
 "impor_socket_recv": ([ctypes.c_int, ctypes.c_int], ctypes.c_char_p),
 "impor_socket_last_len": ([ctypes.c_int], ctypes.c_int),
 "impor_socket_closed": ([ctypes.c_int], ctypes.c_int),
 "impor_socket_send": ([ctypes.c_int, ctypes.c_char_p], ctypes.c_int),
 "impor_socket_close": ([ctypes.c_int], ctypes.c_int),
 "impor_socket_close_server": ([ctypes.c_int], ctypes.c_int),
}
for n,(a,r) in sig.items():
    f = getattr(dll, n); f.argtypes = a; f.restype = r
srv = dll.impor_socket_listen(b"127.0.0.1", 0); port = dll.impor_socket_port(srv)
payload = "中文请求体测试".encode("utf-8")
def client():
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.sendall(payload[:1]); time.sleep(0.05)
    s.sendall(payload[1:5]); time.sleep(0.05)
    s.sendall(payload[5:]); time.sleep(0.2); s.close()
t = threading.Thread(target=client); t.start()
cid = dll.impor_socket_accept(srv, 3000)
acc = b""
while True:
    r = dll.impor_socket_wait(cid, 2000)
    if r != 1: print("wait:", r); break
    chunk = dll.impor_socket_recv(cid, 4096)
    n = dll.impor_socket_last_len(cid); closed = dll.impor_socket_closed(cid)
    print("chunk=%r bytes=%d closed=%d" % (chunk, n, closed))
    if chunk: acc += chunk
    if closed: break
print("assembled:", acc.decode("utf-8"), "| equal:", acc == payload)
dll.impor_socket_close(cid); t.join(); dll.impor_socket_close_server(srv)
