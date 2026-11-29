# bindings/socket —— Impor 的 TCP 套接字绑定（v5.10.0 新增）

这一层解决的是「Impor 不能当服务端」这个硬门槛。`ffi_call` 只能「传值 → 拿返回值」，
而 Winsock 的 `accept` / `recv` 是「阻塞等 + 往缓冲区里读出参」，直接 ffi 调不动。
所以这里用一个薄 C 层（`impor_bind_socket.c`，约 500 行）把句柄压成小整数，
把读到的字节当 UTF-8 文本返回，Impor 侧只看到 `int` / `cstr` 两种类型。

## 文件

| 文件 | 作用 |
| --- | --- |
| `impor_bind_socket.c` | 绑定实现（Winsock2，id 表管句柄） |
| `impor_bind_socket.dll` | 编译产物（x64，约 118 KB） |
| `build.bat` | 一键重建（要求 PATH 里有 64 位 gcc） |
| `selftest.impor` | 纯 .impor 回环自测，10 项：监听/临时端口/连接/accept/peer/收发回环/超时/关闭 |
| `selftest_utf8.py` | 中文跨块拼接验收（一次请求被切成 1+4+剩余字节仍能还原，验 C 层 carry 缓冲） |
| `demo.impor` | Impor 写的回显服务，真实 HTTP 客户端实测 200 |

配套的 Impor 侧包装是 `impor/std/socket.impor`；协议层（HTTP/1.1）在 `impor/std/httpd.impor`，
示例服务在 `apps/impor_httpd/`。

## 重建

```bat
set PATH=C:\Program Files (x86)\Dev-Cpp\MinGW64\bin;%PATH%
cd /d "C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\bindings\socket"
build.bat
```

等价的手工命令（`-Wall` 应当零警告）：

```bat
gcc -shared -O2 -Wall -o impor_bind_socket.dll impor_bind_socket.c -lws2_32
```

**位宽必须和解释器一致**：`impor run` 是 64 位 CPython，所以 DLL 也必须 64 位。
随包的 `impor/tcc/win32` 只有 32 位 tcc，用不了。

## 导出函数

```
int  impor_socket_init()                          启动 Winsock（幂等），1/0
int  impor_socket_listen(cstr host, int port)     监听，返回服务端句柄 1..8（port=0 由系统分配）
int  impor_socket_port(int srv)                   实际监听端口
int  impor_socket_accept(int srv, int timeout_ms) 等连接：>0 连接句柄 / 0 超时 / -1 错
int  impor_socket_wait(int conn, int timeout_ms)  是否可读：1/0/-1
cstr impor_socket_recv(int conn, int max_bytes)   读一段（对端关闭返回空串）
int  impor_socket_last_len(int conn)              上一次 recv 交付的字节数
int  impor_socket_closed(int conn)                对端是否已关闭：1/0
int  impor_socket_send(int conn, cstr data)       写一段，返回字节数 / -1
int  impor_socket_close(int conn)                 关闭连接
int  impor_socket_close_server(int srv)           关闭监听
int  impor_socket_nodelay(int conn)               关 Nagle
cstr impor_socket_peer(int conn)                  "ip:port"
cstr impor_socket_last_error()                    最近一次错误文本
int  impor_socket_count()                         当前占用的连接句柄数
int  impor_socket_bytelen(cstr s)                 UTF-8 字节长度（HTTP 的 Content-Length 必须按字节）
```

## 实现要点（踩过的坑）

- **监听口非阻塞 + `select` 做超时**：`accept` 的超时要靠自己算，`FIONBIO` 打开监听口，
  `select` 等 `readfds`，超时返回 0（**不是错误**）。
- **`accept` 出来的连接要显式设回阻塞**：从非阻塞监听口继承来的连接如果也是非阻塞，
  `recv` 会立刻返回 `WSAEWOULDBLOCK`，表现是「空转 + 读不到数据」。
- **UTF-8 跨块凑字**：TCP 一次读到的可能是半个汉字。每个连接带 `carry[8]`，只交付完整字符，
  剩下的进 carry 等下一块（`selftest_utf8.py` 专门验这个）。
- **`bytelen` 必须按字节**：Impor 的 `len()` 是字符数，中文 1 个字符 = 3 字节；
  HTTP 的 `Content-Length` 只能用字节，所以 C 侧用 `strlen` 另给一个。
- **句柄压缩**：`MAX_SRV=8`、`MAX_CONN=64`，越界明确报错而不是静默截断；
  `CRITICAL_SECTION` 惰性初始化，`WSAStartup` 幂等（`init` 可以被调多次）。

## 边界（写清楚，不装没这回事）

- 传输按 **UTF-8 文本**处理，Impor 字符串装不下 NUL，所以二进制响应（图片/压缩包）发不出去，
  收也一样（NUL 之后的内容会丢）。要发二进制得先把绑定扩展成 `bytes` 类型，本版没做。
- 没有 TLS。要 HTTPS，前面挂 nginx / 反代，Impor 只跑明文 HTTP。
- 单进程 8 监听 / 64 连接，够小服务；再大要重做连接表。

## 验收

```bat
python Impor.py run bindings\socket\selftest.impor  :: 10 项回环（监听/端口/连接/收发/超时/关闭）
python bindings\socket\selftest_utf8.py   :: 中文被切成 1+4+剩余字节仍完整还原
python Impor.py run apps\impor_httpd\verify.impor  :: 28 项端到端（HTTP/1.1、路由、静态文件、并发）
```

实测结果：`selftest.impor` 10/10 通过，`demo.impor` 的回显服务能被真实 HTTP 客户端拿到 `200`，
`std/httpd` 的 28 项端到端验收 28/28 通过。
