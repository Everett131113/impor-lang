# bindings/ipc —— 命名管道绑定（v5.10.0 新增）

WebView2 宿主与 Impor 之间原来靠「写文件 + 200ms 轮询」，延迟高、丢消息、还留一堆临时文件。
这一层给它换成 Windows 命名管道（`\\.\pipe\<名字>`），双向、逐行、即时。

`impor_bind_ipc.c` 约 400 行，导出 12 个函数；Impor 侧包装是 `impor/std/ipc.impor`。

## 文件

| 文件 | 作用 |
| --- | --- |
| `impor_bind_ipc.c` | 绑定实现（Win32 命名管道，id 表管句柄，客户端 + 服务端） |
| `impor_bind_ipc.dll` | 编译产物（x64，约 115 KB） |
| `build.bat` | 一键重建 |
| `selftest.impor` | 11 项回环验收（serve/accept/open/write_line/poll/line/中文/批量行/close） |
| `_probe.py` | 调试探针（faulthandler 栈转储，开发诊断用） |

## 重建

```bat
set PATH=C:\Program Files (x86)\Dev-Cpp\MinGW64\bin;%PATH%
cd /d "C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0\bindings\ipc"
build.bat
```

## 导出函数

```
int  impor_ipc_serve(cstr name, int timeout_ms)   建服务端管道实例，返回句柄 1..8
int  impor_ipc_accept(int h, int timeout_ms)      等客户端连上来：1 已连接 / 0 超时 / <0 错
int  impor_ipc_open(cstr name, int timeout_ms)     连管道（自动补 \\.\pipe\ 前缀），返回句柄 1..8
int  impor_ipc_write(int h, cstr data)             写一段，返回字节数 / -1
int  impor_ipc_write_line(int h, cstr line)        写一行（自动补 \n）
int  impor_ipc_poll(int h, int timeout_ms)         等行：>0 就绪行数 / 0 超时 / <0 对端关闭
cstr impor_ipc_line(int h)                         取一行（没有则空串）
int  impor_ipc_lines(int h)                        当前队列里有多少行
int  impor_ipc_closed(int h)                       对端是否已关闭
int  impor_ipc_close(int h)                        关一个
int  impor_ipc_close_all()                         全关
cstr impor_ipc_last_error()                        最近一次错误文本
```

## 行协议

- 一行一条消息，`\n` 分隔，容忍 `\r\n`（读的时候自动剥掉 `\r`）。
- 单向缓冲上限 256 KB、单行 64 KB，超了报错而不是静默截断。
- `poll` 返回的是**就绪行数**，调用方自己循环 `line()` 取完。
- 队列按整行进 buffer：一次 `ReadFile` 读到 3 行，`lines()` 就是 3。

## 致命坑：别在同一个同步句柄上同时开读线程和写

第一版起了后台线程做阻塞 `ReadFile`，结果 `WriteFile` 排在同一个**同步句柄**的 I/O 队列后面，
双方互等 —— 写一个 `"hello"` 就永久卡死（CPU 0、进程挂在 `WriteFile`）。
`_probe.py` 用 `faulthandler` 定位到卡死点后才明白过来。

现在的做法：**不开读线程**。用 `PeekNamedPipe` 查「已就绪字节数」，
只读已经就绪的那一部分（内部叫 `read_ready`），`poll` 的超时用 1ms `Sleep` 循环。
这样读写不会互相堵塞，也没有线程退出的收尾问题。

另一个坑：`gcc -o ... dll` 报 `Permission denied`，往往是上一次卡死的 python 进程还映射着
这个 DLL —— 先 `taskkill` 掉那个 python 再编。

## 验收

```bat
python Impor.py run bindings\ipc\selftest.impor   :: 11/11
```

11 项分别是：建服务端管道、客户端连上、accept 握手、写行、poll 等回复、内容正确、
UTF-8 中文往返、批量三行全部入队、close 后标记关闭、重复 close 不崩。当前 11/11 通过。

WebView2 侧的接法见 `bindings/webview2/README.md`（宿主加 `--pipe <名字>`，
页面消息走 `WebMessageReceived` → 管道，Impor 侧用 `std.ipc` 读）。
