# bindings/webview2 —— 原生窗口 + HTML 界面（A 档二，v5.10.0）

给 Impor 一个「能显示网页的原生窗口」。窗口是真的 Win32 窗口（WinForms），页面由系统自带的
Edge WebView2 渲染，逻辑仍然写在 Impor 里。这样界面可以做得很漂亮（CSS/Canvas/SVG 随便用），
又不用给 Impor 装任何浏览器引擎。

**5.10.0 的变化：双向通信默认改走命名管道**，不再靠「文件总线 + 宿主 200ms 轮询」。页面
postMessage 到 Impor 是即时到达（内核唤醒，不是定时器），Impor 写一行 JS 宿主立刻执行。

## 为什么不是纯 C

WebView2 是 COM 组件，创建它要 `CoCreateInstance` + 一串事件回调（`NavigationCompleted`、
`WebMessageReceived`……）。而 Impor 的 `ffi_call` 只有"调用→返回"，没有回调函数指针，在纯 C + tcc
里手搓 COM vtable 既不可靠也没必要。

所以这里用 **.NET Framework 自带的 `csc.exe`** 编一个独立小宿主 `impor_webview_host.exe`
（14848 字节，只依赖 WebView2 官方托管库 + `WebView2Loader.dll`）。Impor 侧只需一次
`ShellExecuteW` 把它拉起来，然后 `std.ipc` 连它的管道。

## 目录

```
bindings/webview2/
├── impor_webview_host.cs          宿主源码（一个 Form + 管道线程 + 取件定时器）
├── impor_webview_host.exe         编译产物（14848 字节）
├── Microsoft.Web.WebView2.Core.dll      703328 字节（nuget Microsoft.Web.WebView2, lib/net462）
├── Microsoft.Web.WebView2.WinForms.dll   38752 字节
├── WebView2Loader.dll             195424 字节（build/native/x64，必须与 exe 同目录）
├── build.bat                      一键重编
├── selftest.impor                 无人值守验收（起宿主 + 管道收发 + 截图，纯 .impor）
└── demo/
    ├── index.html                 演示页面（深色卡片 + 一个按钮）
    ├── demo.impor                 Impor 侧：启动窗口 + 管道通信
    └── .impor/ffi_allow.json      允许清单（impor_bind_ipc / kernel32 / shell32 …）
```

管道客户端本身在 `bindings/ipc/impor_bind_ipc.dll`（C，Winsock 无关，纯 kernel32），
Impor 侧包装在 `impor/std/ipc.impor`。

## 通信通道（5.10.0 默认：命名管道）

```
Impor  ──写一行 JS──►  \\.\pipe\<名字>  ──宿主后台线程读──►  ExecuteScriptAsync
Impor  ◄──poll 取行──   \\.\pipe\<名字>  ◄──WebMessageReceived──  页面 postMessage 的 JSON
```

行协议（一行一条，`\n` 结尾，UTF-8）：

- 宿主 → Impor：页面消息是 JSON；宿主自身日志以 `#log ` 开头（导航结果、连接/断开、截图路径）。
- Impor → 宿主：一行一段 JS；`#log xxx` 只记日志不执行。

页面里的接口只有一个：

```js
chrome.webview.postMessage({ type: "hello", text: "你好" });   // 页面 → Impor
window.imporLog = function (s) { /* 可选：接收 Impor 注入的日志 */ };
```

### 文件总线（保留兼容）

`--bus-in` / `--bus-out` 还在，语义与 5.8 一致（bus-in 一行一段 JS、必须 `\n` 结尾、`#` 开头忽略；
bus-out 一行一个 JSON、`#log ` 为宿主日志；宿主启动清空 bus-out）。适合不需要低延迟、
或者对端不是 Impor 的场景。**两个通道可以同时开**。

## 宿主参数

```
impor_webview_host.exe --html <页面路径或 http(s) URL> [--title 标题] [--w 960] [--h 680]
                       [--pipe <管道名>]                    # 推荐：命名管道
                       [--bus-in in.txt] [--bus-out out.txt]  # 兼容：文件总线
                       [--shot out.png --shot-delay 2000]    # 导航完成后延时截图再自动退出
                       [--devtools]                          # 允许 F12 调试
```

`--shot` 是为自动化验收准备的：截完图自己 `Close()`，适合 CI 或无人工场景。

## 跑 demo

```bat
python Impor.py run bindings/webview2/demo/demo.impor
```

`demo.impor` 三段：`ShellExecuteW` 启动宿主（带 `--pipe`）→ `ipc.open` 连管道 →
`ipc.poll` 打印页面消息，收到第一条后 `ipc.write_line` 注入 `imporLog(...)` 证明反向通道。

无人值守验收（纯 `.impor`）：

```bat
python Impor.py run bindings/webview2/selftest.impor
```

它会自己起宿主、收 `#log` 与页面 JSON、发一行 JS、等截图落盘，最后打印通过数。

## 已验证（5.10.0，Windows + WebView2 Runtime）

| 项 | 结果 |
|---|---|
| 管道连接 | `ipc.open` 8000ms 内连上，宿主日志出现 `pipe connected` |
| 页面 → Impor | 收到 `{"type":"ready","title":"Impor 应用"}`（JSON 合法） |
| Impor → 页面 | 注入 `imporLog('selftest ping')`，截图里日志区出现 `[Impor] selftest ping` |
| 中文渲染 | 截图确认标题、中文说明、按钮、日志区全部渲染 |
| `--shot` | 生成 PNG 并自动退出 |
| 自动化 | `selftest.impor` 7/7 通过 |

## 踩过的坑（改代码前先看）

1. **`[STAThread]` 必须加在 `Main` 上**。没有它 UI 线程以 MTA 初始化 COM，`CreateAsync` 直接报
   `RPC_E_CHANGED_MODE (0x80010106)`，窗口永远不出来。
2. **`--html` 传相对路径**（`demo/index.html`，配合 `lpDirectory` 设成 bindings/webview2）。
   完整路径里的空格在命令行里必须加引号，容易出错；用相对路径 + 工作目录最省事。
3. **导航要用 `new Uri(full).AbsoluteUri`**，不能用 `.ToString()` —— 后者不转义空格和中文，
   页面会报 `ERR_FILE_NOT_FOUND`。
4. **`WebView2Loader.dll` 必须和 exe 同目录**。系统里只装了 WebView2 Runtime，没有这个 loader。
5. **Impor 侧调 `ShellExecuteW` 的类型表要用 `"str"`**，不是 `"cstr"`：解释器里 `cstr` 是 8 位
   UTF-8 指针，传给 `W` 版 API 会把路径当 ANSI 解读，`ShellExecuteW` 返回 2（文件未找到）。
   完整路径也要写反斜杠，`ShellExecuteW` 不认正斜杠的 `lpFile` / `lpDirectory`。
6. **不要用同步句柄边读边写**。管道客户端第一版在 `CreateFile` 打开的同步句柄上挂了一个阻塞
   `ReadFile` 线程，结果 `WriteFile` 排在同一个文件对象的 I/O 队列后面 → 双方互等，写一个
   "hello" 就永久卡死（CPU 0，进程挂在 WriteFile）。现在改成 `PeekNamedPipe` 查就绪字节 + 只读
   已就绪部分，全程没有阻塞读。
7. **`Timer` 在 WinForms 宿主里要显式写 `System.Windows.Forms.Timer`**：同时 `using System.Threading`
   会让 `Timer` 变成二义（CS0104），`csc` 直接编不过。

## 重新编译

```bat
cd bindings\webview2
build.bat
```

`build.bat` 会调 `C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe`，用 `/target:winexe
/platform:x64` 编出 exe（引用里要带 `System.Core.dll`，管道类型在它里面）。

## 限制

- 只支持 64 位（`/platform:x64`）。
- 宿主 exe 是 .NET Framework 4.x 的，Win7 起就有；WebView2 Runtime 需要单独装（Win10/11 一般自带）。
- 管道是 `maxInstances = 1`：一个宿主只服务一个 Impor 客户端；断开后宿主会重建实例等重连。
- 没有窗口尺寸/位置持久化、没有多窗口管理，一个 Impor 进程对应一个宿主。
- 这一层目前建议跑在解释器（`impor run`）上。native（AOT）那条路的 `ffi_call` 对
  `ShellExecuteW` 这类「多字符串参数 + 第 5 个参数上栈」的调用曾经崩在 0xC0000005，
  5.10.0 已按帧布局修正（见 `docs/native64-ffi.md`），但仍建议 AOT 场景用
  `examples/native_ffi_win32` 的写法。
