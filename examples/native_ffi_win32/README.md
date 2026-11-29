# S 档：native 后端直接调用 Win32 API（v5.8.0）

`impor native build` 生成的 exe 不需要 gcc / MSVC / 任何 .dll 依赖，只用 Impor 自己
编码的 x86-64 机器码 + 自己构造的 PE32+ 导入表。v5.8.0 起，这个后端可以直接调用
系统 DLL 里任意导出函数。

## 用法

```impor
var r = ffi_call("C:/Windows/System32/kernel32.dll", "Beep", [880, 200], "bool", ["int", "int"])
```

```powershell
python Impor.py native build examples/native_ffi_win32/native_win32_demo.impor -o native_win32_demo.exe
.\native_win32_demo.exe
```

## 编译期必须确定的部分

| 位置 | 要求 |
| --- | --- |
| 库名（第 1 个参数） | 字面量或常量，可以写全路径；只取文件名进导入表 |
| 函数名（第 2 个参数） | 字面量或常量 |
| 返回类型（第 5 个参数） | `int` / `bool` / `void` / `str`，浮点返回值明确拒绝 |
| 参数类型表（第 7 个参数） | 常量列表，支持 `int` `bool` `i32` `float` `str` `cstr` `ptr` `addr` |

参数值本身**可以是变量**，所以 `VirtualAlloc` 返回的指针能接着传给下一个调用。

## 调用约定

已经等同 Win64 ABI，不需要额外声明：

- 整数/指针参数：前 4 个走 `rcx/rdx/r8/r9`，第 5 个起走 `[rsp+32+8*(i-4)]`
- 浮点参数：走 `XMM0`–`XMM3`，与整数分别计数（和 MSVC 一致）
- 最多 8 个参数

## 中文与宽字符

`ffi_call` 里写 `...A` 结尾的函数名时，编译器自动改调 `...W` 版本，并在运行时用
`MultiByteToWideChar(CP_UTF8, ...)` 把字符串参数转成 UTF-16：

```impor
# 实际调用的是 lstrlenW，返回 4
var n = ffi_call("C:/Windows/System32/kernel32.dll", "lstrlenA", ["中文测试"], "int", ["str"])
```

所以 `MessageBoxA` 这类 A 版 API 弹出来的中文不会乱码。直接写 `...W` 也按宽字符处理。
不是 A/W 结尾的函数（如 SQLite 的 `sqlite3_exec`）按原样传 UTF-8 指针。

## 边界

- 不支持的：回调、结构体按值传递、浮点返回值、运行时决定的库名/函数名。
- 遇到这些会在编译期报 `BackendError` 并提示改用 `impor run`（解释器路径的 FFI 没有这些限制）。
- `impor run` 仍然需要 `.impor/ffi_allow.json` 允许清单；`impor native build` 是编译期烘焙，
  不需要允许清单，但只接受上面那张表里的确定性形式。

## 实测（2026-11-28，Windows 11 + Python 3.11）

| 用例 | 结果 |
| --- | --- |
| `Beep(880,200)` | 返回 1 |
| `Sleep(350)` + `GetTickCount64` 差值 | 579 ms（含调用开销） |
| `lstrlenA("中文测试")` | 4（证明 UTF-8 → UTF-16 转换生效） |
| `VirtualAlloc` → `MultiByteToWideChar`（6 参数） | 11 字符 |
| `WideCharToMultiByte`（8 参数，第 5–8 个实参上栈） | 9 字节 |
| `lround(2.5)` / `lround(3.4)`（浮点走 XMM） | 3 / 3 |
| `MessageBoxA` 中文弹窗 | 正常显示，返回 1 |
