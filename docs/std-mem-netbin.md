# std/mem 与 std/netbin：纯 .impor 的原始内存与真二进制网络（v5.12.0）

这两个模块存在的唯一理由：**让 Impor 能发任意字节**，包括 `0x00` 和 `0xFF`。
全程无 `.py`/`.c`/`.js` 源码，靠 FFI 调系统 DLL。

## 为什么 `cstr` 会被截断

旧路径 `std/socket.send` 把字符串按 C 字符串传下去，`0x00` 就是“字符串结束”。
PNG 这种数据里到处是 `0x00`，所以只能发到第一个 0 字节为止。要突破，必须让 API 拿到 **(地址, 长度)** 而不是 `char*`。

## std/mem

| 函数 | 说明 |
| --- | --- |
| `alloc(n)` | `VirtualAlloc(0, n, MEM_COMMIT\|MEM_RESERVE=0x3000, PAGE_READWRITE=4)`，返回地址（本机实测是 8 位数小整数，能直接当 ffi 的 int 参数） |
| `put8(addr, b)` | `memset(addr, b, 1)` 写一个字节，`b` 取 0..255 |
| `put_bytes(addr, nums)` | 逐字节写一串 0..255 |
| `put32(addr, v)` | 小端写 4 字节（结构体字段用；≥2^31 先折算成负数绕开 c_int 溢出） |
| `put_text(addr, s)` | UTF-8 写文本（自带编码器，避免 std 包循环 import） |
| `zero(addr, n)` | `memset(addr, 0, n)` |
| `save_buf(path, addr, n)` | `CreateFileW(GENERIC_WRITE, CREATE_ALWAYS)` + `WriteFile` 把内存原样落盘 |
| `save_ints(path, nums)` | 直接把一串整数写成二进制文件（`emit.impor` 生成 `.wasm` 就靠它） |

关键实测结论：

- `VirtualAlloc` 返回**低地址小整数**（实测 7,536,640 级），所以“地址”能当普通整数在 Impor 里传递，不需要指针类型。
- 本机 `kernel32.dll` **没有导出** `InterlockedExchange`（原来的设计假设是错的），所以写字节改用 `msvcrt.memset(addr, byte, 1)` 一次一个字节。慢，但任意值都成立。
- FFI **只能把值写进内存，不能把内存读成整数**（`RtlMoveMemory` 只搬不返值）。所以“看请求内容”必须落盘再 `fileread`。

## std/netbin

| 函数 | 说明 |
| --- | --- |
| `startup()` / `cleanup()` | `WSAStartup(0x0202=514)` / `WSACleanup` |
| `listen(port, backlog)` | 手写 16 字节 `sockaddr_in`（family=2、port 大端、127.0.0.1），`socket(2,1,0)` → `bind` → `listen` |
| `accept(lfd)` | 阻塞接受 |
| `send_buf(fd, addr, n)` | `send(fd, addr, n, 0)` —— **这就是二进制的关键** |
| `send_text(fd, s)` | UTF-8 文本发出去（HTTP 头用） |
| `file_size(path)` / `send_file(fd, path)` | `CreateFileW` + `GetFileSize` + `ReadFile` 进内存，再 `send_buf` 原样发 |
| `recv_to_file(fd, path, max)` | `recv` → `WriteFile` 落盘（请求头之后用 `fileread` 解析） |
| `close_sock(fd)` | `closesocket` |

## FFI 白名单（踩过的两个坑）

1. `ffi_call` 对**绝对路径**的库名会做“编译期允许清单”校验，不在清单里就 `FFIAccessError`。
2. 但对**裸库名**（`"kernel32.dll"`），模块内会按脚本目录做文件存在性检查，报“原生库不存在：…apps\impor_binhttp\kernel32.dll”。

最终可行组合：**库名写绝对路径**（`C:/Windows/System32/xxx.dll`）+ **把库名登记进项目根 `.impor/ffi_allow.json`**。
`IMPOR_FFI_ALLOW` 环境变量和 `apps/xxx/.impor/ffi_allow.json` 在这条路径下都不生效（实测排除）。

## 端到端证据

见 `apps/impor_binhttp/README.md`：PNG 20,798 字节 sha256 全同、`0x00..0xFF` 256 字节完整、经 nginx TLS 后仍然一致。
