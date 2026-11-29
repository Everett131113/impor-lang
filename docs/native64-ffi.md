# native64 的 ffi_call：帧布局与 5.10.0 的栈错位修复

这份文档只讲一件事：`impor native` 后端发一条 Win64 原生调用时，**参数字符串的暂存区放在
栈的哪个位置**，以及 5.10.0 修掉的那个错位。改 `impor/native64.py` 的人先看这里。

## 一、函数的栈帧长什么样

prologue（`_emit_function`）：

```
push rbp
mov  rbp, rsp
push rbx / r12 / r13 / r14 / r15 / rdi      ; 6 个非易失寄存器，48 字节
sub  rsp, work                              ; work = _work_size(fn)，16 对齐
```

所以 `rsp = rbp - 48 - work`，工作区从 `rbp-48` 往下长。各区域**按加入顺序从高地址向低地址排列**：

| 区域 | 大小 | 寻址方式 | 偏移函数 |
| --- | --- | --- | --- |
| 整数 spill 槽 | `8 * slot_count` | `rbp` 相对 | `_store_to` / 分配器 |
| 浮点槽 | `8 * 每个 float 名` | `rbp` 相对 | `_float_disp` |
| intbuf（兼 dtoa 输出） | 32（有 print 才有） | `rbp` 相对 | `_intbuf_disp` |
| 内建字符串结果缓冲 | `32 * strbuf_count` | `rbp` 相对 | `_strbuf_disp` |
| ffi 参数暂存 + 宽字符 + 返回值缓冲 | `16 + 64 + 520*nstr + 1024*nret` | `rbp` 相对（5.10.0 起） | `_ffi_base_disp` / `_ffi_tmp_disp` / `_ffi_wbuf_disp` / `_ffi_ret_disp` |
| 系统内建宽字符工作区 | `64 + 520*wcnt` | `rbp` 相对 | `_sys_base_disp` / `_sys_tmp_disp` / `_sys_wbuf_disp` |
| **调用区（必须紧贴 rsp）** | `16 对齐(32 + 8*max_stack)` | `rsp` 正偏移 | `call_area[fn]` |

最后一行是硬约束：Win64 传出参数的第 5 个起放在 `[rsp+32]`、`[rsp+40]`…，shadow space 是
`[rsp+0..32)`。**只有 `call_area` 紧贴 `rsp` 时这些偏移才指向正确的地方**，所以 `_work_size`
必须把 `call_area` 放在最后相加。

## 二、5.10.0 之前错在哪

老代码有两处互相矛盾：

1. `_work_size` 里 `size += call_area` 排在 ffi/系统区**前面** → 实际上 ffi 区在 `call_area`
   **下面**（`rsp` 更低的位置）。
2. `_emit_ffi_call` 却用 `rsp + call_area + FFI_GAP` 当暂存区起点。

结果：`tmp(i)` / `wbuf(j)` 全指到 **slot / strbuf 那片内存**上（也就是帧的上半部分），
`call_area` 本身反而被空着。短字符串时只写前几十字节，坏得不明显；一旦
`MultiByteToWideChar` 写满 520 字节宽字符缓冲，就会盖掉还在用的变量槽，
再拿被写坏的指针去调下一层（5.8 记录的 `ShellExecuteW` 之后 `0xC0000005` 就是这个形状）。

- 老写法：`base = ca + FFI_GAP`，`tmp(i) = base + 8*i`（`rsp` 相对，正偏移）
- 新写法：`tmp(i) = _ffi_base_disp(fn) + 8*i`（`rbp` 相对，负偏移），且 `_work_size` 里
  `call_area` 最后加

## 三、ffi 区内部怎么编号（5.10.0 起）

`_ffi_base_disp(fn)` = 整个 ffi 块**最低地址**的 `rbp` 负偏移，块内自下而上编号，写满即止：

```
_ffi_tmp_disp(i) = base + 8*i                 ; i = 0..7，暂存 8 个参数值
_ffi_wbuf_disp(j) = base + 64 + 520*j         ; j = 0..nstr-1，每个 260 个 UTF-16 码元
_ffi_ret_disp(k)  = base + 64 + 520*nstr + 1024*k
```

`nstr` = 该函数里所有 wide ffi 调用的字符串参数总数（`ffi_str_count`），`nret` = 返回字符串
且已改调 W 版的调用点数（`ffi_ret_count`）。老版本 `nret` 不存在，`str/cstr` 返回值会直接把
`RAX` 当字符串指针用 —— 5.10.0 补了 `_emit_ffi_str_result`：wide 的先用
`WideCharToMultiByte(CP_UTF8, 0, rax, -1, buf, 1024, NULL, NULL)` 转回 UTF-8，再 `__rt_str_new`
拷成托管字符串；非 wide 的（`...A` 且没被改成 W 的场合）直接 `__rt_str_new`。

## 四、验证方法（改完必须跑）

```bat
cd /d "C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
python Impor.py native build tests\probes\native_ffi_layout.impor -o native_ffi_layout.exe
python Impor.py native build tests\probes\native_ffi_wide.impor -o native_ffi_wide.exe
native_ffi_layout.exe
native_ffi_wide.exe
python -m unittest tests.test_native64 tests.test_v42_native_run tests.test_native_gc
```

期望：`native_ffi_layout` 的 `total` 恒为 504、`marks` 一直是 `ABCDEFGH`；`native_ffi_wide` 的
`GetCommandLineA` 能打印出真实命令行（不再是单个引号）、20 轮长中文串参数后 `acc = -20`；
`test_native64` 除 1 个历史 float 用例（`test_float_mixed_and_loop`，与 ffi 无关）外全绿。

## 五、已知边界（不装没这回事）

- `int` 返回值按 `RAX` 全 64 位读。Win32 的 32 位返回值走 `EAX`（高 32 位被清零），所以
  `INVALID_FILE_ATTRIBUTES` 这类「-1」会打印成 `4294967295`，判等时按无符号处理或先 `to_num`。
- 一个 `ffi_call` 最多 8 个参数（第 5 个起上栈），`max_stack = nargs - 4` 直接决定 `call_area`。
- `float` 返回值仍然不支持（编译期 `BackendError`，提示改用 `impor run`）。
- 所有 ffi 调用点都在编译期烘焙：库名/函数名/类型表必须是常量，要运行时决定请用 `impor run`
  的解释器路径（走 ctypes）。
