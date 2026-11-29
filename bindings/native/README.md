# bindings/native —— Impor 的系统能力绑定层（A 档一）

Impor 的 `ffi_call` 能直接调任何 Windows dll，但"文件对话框、剪贴板、截图、串口、托盘气泡"这几类
调用要么参数结构体太复杂（`OPENFILENAMEW`），要么需要缓冲区来回搬运。这个薄 C 层把它们收成
13 个平铺直叙的函数，Impor 侧一次 `ffi_call` 就能用完。

产物：`impor_native.dll`（10752 字节，64 位，13 个导出）。
编译器：随包 tcc（`impor/tcc/win32/x86_64-win32-tcc.exe`），不需要 MSVC / gcc。

## 导出函数

| 函数 | 签名 | 返回 | 说明 |
|---|---|---|---|
| `im_version` | `int im_version(void)` | 版本号 | 当前 580，用于确认 dll 是新的 |
| `im_open_file` | `(title, filter, out, outsz)` | 1 选中 / 0 取消 | 打开文件对话框，选中路径以 UTF-8 写入 `out` |
| `im_save_file` | `(title, filter, default_name, out, outsz)` | 1 / 0 | 保存文件对话框，带覆盖确认 |
| `im_clip_set` | `(text)` | 1 / 0 | 写系统剪贴板（CF_UNICODETEXT） |
| `im_clip_get` | `(out, outsz)` | 字节数 / 0 | 读剪贴板，UTF-8 写入 `out` |
| `im_screenshot` | `(path)` | 1 / 0 | 全屏截图存为 24 位 BMP（路径以 .bmp 结尾） |
| `im_serial_open` | `(port, baud)` | 句柄 / 0 | 打开串口，如 `"COM3", 115200` |
| `im_serial_write` | `(h, data, n)` | 1 / 0 | 写串口 |
| `im_serial_read` | `(h, out, outsz, timeout_ms)` | 字节数 | 读串口，超时返回 0 |
| `im_serial_close` | `(h)` | void | 关串口 |
| `im_toast` | `(title, msg, seconds)` | 1 / 0 | 托盘气泡通知；**本函数会阻塞 seconds 秒**再收回图标 |
| `im_file_append` | `(path, text)` | 1 / 0 | 追加一行（自动补 CRLF），文件不存在则创建 |
| `im_file_read_from` | `(path, offset, out, outsz)` | 字节数 / 0 | 从字节偏移 `offset` 读一段，用于"增量读日志/总线" |
| `im_file_read_print` | `(path, offset, outsz)` | 新偏移 | 同上一功能，但读出来**直接按控制台代码页打到 stdout**，Impor 侧不用缓冲区（给 AOT 用，native 后端没有 `ffi_alloc`） |

约定（全体函数统一）：

- 字符串入参一律 UTF-8，dll 内部转 UTF-16 再调 Win32 `W` 版，中文不会乱码；
- 字符串出参由调用方给缓冲区 `(out, outsz)`，dll 负责 UTF-8 编码写入；
- 失败一律返回 `0`（不用 -1，避免 64 位 ABI 下被读成 4294967295）；
- `filter` 用 `|` 分隔，例如 `"文本文件 (*.txt)|*.txt|所有文件 (*.*)|*.*"`。

## 编译

```bat
cd bindings\native
..\..\impor\tcc\win32\x86_64-win32-tcc.exe -shared -rdynamic -o impor_native.dll impor_native.c ^
    kernel32.def user32.def gdi32.def comdlg32.def shell32.def
```

三个必须知道的点：

1. **`-rdynamic` 不能省**。不加它 dll 也能加载，但导出符号查不到，运行时报
   `function 'im_version' not found`。
2. **不能 `#include <windows.h>`**。tcc 自带的 winapi 头是精简版：没有 `commdlg.h`、
   `shellapi.h`、`objbase.h`，`windows.h` 里也没有 `MultiByteToWideChar`、`CP_UTF8`。
   所以 `impor_native.c` 完全自包含：自己 typedef 全部类型、定义常量、声明全部 API。
3. **comdlg32 / shell32 的 .def 是手写的**。tcc 的 `lib\` 只带 kernel32/user32/gdi32/msvcrt，
   本目录里的 `comdlg32.def`（GetOpenFileNameW / GetSaveFileNameW）与 `shell32.def`
   （Shell_NotifyIconW）就是补这两个缺口。

## 在 Impor 里怎么用

```impor
var lib = "C:/.../bindings/native/impor_native.dll"

# 复制一段文字进剪贴板
ffi_call(lib, "im_clip_set", ["Impor 剪贴板测试"], "int", ["cstr"])

# 读回来：先申请缓冲区，再传地址
var buf = ffi_alloc(1024)
var n = ffi_call(lib, "im_clip_get", [buf, 1024], "int", ["addr", "int"])
if n > 0
    print("剪贴板内容：", ffi_read_str(buf))

# 文件对话框：返回 1 才有选中的路径
var ok = ffi_call(lib, "im_open_file",
    ["选择文件", "文本文件 (*.txt)|*.txt|所有文件 (*.*)|*.*", buf, 1024],
    "int", ["cstr", "cstr", "addr", "int"])
if ok > 0
    print("选中：", ffi_read_str(buf))
```

### 类型表怎么填（关键）

| 后端 | 字符串参数 | 说明 |
|---|---|---|
| `impor run`（解释器，默认走原生子进程） | `cstr` = UTF-8 `char*`；`str` = 宽字符指针 | 调 Win32 `W` 版函数必须用 `str` |
| `native build`（AOT） | `str` / `cstr` 都当 UTF-8 指针；函数名以 `A`/`W` 结尾时自动 `MultiByteToWideChar` 转 UTF-16 | 调 `W` 版用 `cstr` 也行 |

本 dll 的字符串入参是 UTF-8 `char*`，两个后端都用 **`cstr`**。

缓冲区一律 `ffi_alloc(n)` 取 token + 类型写 **`addr`**，读出内容用 **`ffi_read_str(token)`**；
不要用 `ffi_read_str_at(addr)` 去读 `ffi_alloc` 的 token（那是真实地址，会 0xC0000005 崩）。

## 自检

```bat
python Impor.py run bindings/native/smoke.impor       :: 版本 / 剪贴板 / 截图
python Impor.py run bindings/native/test_misc.impor   :: 托盘气泡 / 串口错误路径
python Impor.py run bindings/native/test_dialog.impor :: 两个文件对话框
```

需要先登记允许清单，`bindings/native/.impor/ffi_allow.json` 已含
`impor_native.dll`、`kernel32.dll`、`user32.dll`、`gdi32.dll`、`comdlg32.dll`、`shell32.dll`。

## 实测结论（5.8.0，Windows 11 64 位）

| 项 | 结果 |
|---|---|
| `im_version` | 580 |
| 剪贴板写→读 | 往返 26 字节，中文一致 |
| 全屏截图 | BMP 5308470 字节，可正常打开 |
| `im_open_file` / `im_save_file` | 对话框标题正确，取消返回 0，选中返回 1 并回填路径 |
| `im_toast` | 返回 1，实测阻塞 3062ms（seconds=3） |
| `im_file_append` / `im_file_read_from` | 往返 33 字节两行正确，从尾部续读返回 0 |
| `im_serial_open("COM9")` | 返回 0（无此串口，错误路径正常） |

## 限制

- **只有 64 位**。32 位版需要给所有 Win32 声明加 `__stdcall` 并用 32 位 Python，暂未提供。
- **串口只验证了错误路径**：本机没有串口设备，真实收发未实测。
- `im_toast` 是同步阻塞设计（弹气泡 → 等 seconds 秒 → 收回），不想等就用 `im_file_append` 之类的替代通道。
- 截图固定全屏 24 位 BMP，没有区域选择参数。
- 解释器路径（`impor run`）完整可用；AOT（`native build`）能编译、能加载本 dll，但对
  `ShellExecuteW` 这类「多个字符串参数 + 第 5 个参数上栈」的 ffi 调用还有已知问题（0xC0000005），
  建议这类调用留在解释器侧。
