# imcc —— Impor 原生编译器（第四阶段：全特性 + FFI + 纯 Impor 自举）

用 **Impor 自己**（`imcc.impor`，1794 行纯 .impor，76,695 字节）把 `.impor` 翻译成 C，再由仓库自带 tcc 编成 exe。
**不依赖 Python**：仓库里已经没有 `.py` 了，自举链由 `build\imcc.exe` 自己撑起来。

## 用法（在仓库根目录执行）

```powershell
# 0) 自举验证（纯 Impor，全绿说明闭环仍成立）
.\selfhost\imcc\bootstrap.ps1

# 1) 改完 imcc.impor 后重建编译器本体（用现有 imcc 编自己，不需要 Python）
.\build\imcc.exe selfhost\imcc\imcc.impor -o build\imcc.exe
& "impor\tcc\win32\tcc.exe" selfhost\imcc\imcc.imcc.c -o build\imcc.exe

# 2) 编译任意受支持的 .impor（一步出 exe）
.\selfhost\imcc\imcc.ps1 selfhost\imcc\t1.impor

# 3) 只看生成的 C
.\build\imcc.exe selfhost\imcc\t1.impor -c
```

产物：`目标.imcc.c`（中间 C）+ `目标.exe`。

## 已支持

| 类别 | 内容 |
| --- | --- |
| 字面量 | int / float / str / bool / null、`[a, b]`、`{"k": v}` |
| 变量 | `var` `set` `const` `let`、赋值与 `+= -= *= /= %=`、**中文标识符**（`var 中文 = "…"`，内部按码位转成 `x_u20013…`） |
| 下标/切片 | `a[i]` 读写、`s[a:b]` `s[:b]` `s[a:]` `s[::2]` `s[::-1]`（列表与字符串，负下标、负步长都支持，**按字符**而非字节） |
| 属性 | `obj.field` 读、`set obj.field = v`（对象就是字典，字段即键） |
| 运算 | `+ - * / % **`、比较、`and or not`、一元负号 |
| 流程 | `if / elif / else`、`while`、`for x in range(n)`、`for x in 列表/字典`、`break / continue / pass` |
| 单行块 | `if 条件 { 语句 }`（先展开成缩进多行再解析） |
| 函数 | `def`、参数（**不限个数**：前 3 个进 `a0~a2`，其余打包进 `rest` 列表）、`return`、递归、互相调用 |
| 闭包 | 嵌套 `def`、按值捕获外层自由变量、函数当返回值、`f2(5)` 动态调用（`vcall0~3`，`vcall3` 带 `rest`） |
| 枚举 | `enum Color` + 成员行 `RED` / `GREEN = 5`（自动递增，显式值优先），`Color.RED` 编译期折成整数常量 |
| 类/结构体 | `class X` / `class X(Base)` / `struct P`、字段默认值、`__init__`、方法、`super().m()`、`new X(...)`（struct 无 `__init__` 时按字段顺序位置赋值） |
| 异常 | `exception E`、`raise E("msg")`、`try / catch E e / catch err / finally`（setjmp 实现，`e.msg` 可取消息） |
| 模块 | `import m`（**同目录**加载 `m.impor`）、`m.VAR` / `m.func()` 点号访问、模块级变量跨调用保持（如 `m_state` 的 `acc`）、`export` 行可写（当前不校验可见性） |
| 内建 | `print len str int float type abs trim strcut strfind strsplit div` `arrappend has_key keys fileread filewrite args ord strlines` `chr` |
| FFI | `ffi_open` `ffi_call` `ffi_alloc` `ffi_free` `ffi_read_str_at` `ffi_write_str_at` `ffi_read_int_at` `ffi_write_int_at`（直接调 Win32 / 任意 DLL，编译期展开成强类型函数指针） |

### FFI（直接调 Win32/DLL）

```impor
var u = ffi_open("user32.dll")
var k = ffi_open("kernel32.dll")
var w = ffi_call(u, "GetSystemMetrics", [0], "int", ["int"])      // 屏幕宽
var h = ffi_call(k, "GetModuleHandleA", [null], "ptr", ["cstr"])   // exe 基址
var b = ffi_alloc(64)
ffi_write_str_at(b, "hello ffi")
print(ffi_read_str_at(b))
ffi_free(b)
ffi_call(k, "Sleep", [100], "void", ["int"])                       // 无返回值也支持
```

`ffi_call(库句柄, "函数名", [实参…], "返回类型", ["参数类型"…])` 的规则：

- 第 2/4 参必须是**字符串字面量**，第 5 参必须**字符串字面量列表**，实参个数要等于类型个数（编译期就能全部查出来，错一个直接报错）。
- 类型：`int`/`i32`/`bool` → `int`，`long`/`i64` → `long long`，`addr`/`ptr`/`handle` → `void *`，`cstr`/`str` → `char *`，`float`/`double`，`void`。
- `cstr` 位置传 `null` 会变成真正的空指针（不是字符串 `"None"`）。
- 生成的是 `({ typedef RET (WINAPI *VF)(…); VF vf=(VF)vffi_addr(句柄,"函数名"); … vf(实参…) … })` 语句表达式：**必须带 `WINAPI`（`__stdcall`）**，32 位下按 cdecl 调 Win32 会直接崩栈；tcc 又不允许 `(WINAPI *)(…)` 这种 cast 直接当 callee 调用，只能先落到块内 typedef 变量再 call。
- 参数与返回值**最多 8 个**（`CreateWindowEx` 的 12 参塞不进，`win.impor` 的路子是用 `CreateWindow` 等拆开）。
- 默认按 `__stdcall`（`WINAPI`）调。**要调 CRT 的 cdecl 函数（`msvcrt.dll` 的 `_getch` / `_kbhit` / `_spawnl` 等），把类型表第一位写成 `"cdecl"`**：
  `ffi_call(m, "_spawnl", [0, exe, exe, null], "int", ["cdecl", "int", "cstr", "cstr", "cstr"])`，它会生成 `(int (__cdecl *)(...))` 而不是 `WINAPI`；变参用类型表末尾的 `"..."` 表示。
- 返回 `char *` 时按 `vstr` 包一层；`ffi_read_int_at` / `ffi_write_int_at` 用来读写指针里的 4 字节（拿 `GetConsoleMode` 的模式值、拼 `COORD` 都靠它）。

### 语义对齐要点

- `len` / `strcut` / `strfind` / `ord` 全部**按字符**工作（`len("中文ab")=4`、`ord("中")=20013`）。
- 容器打印是 Python 风格：`[1, 2, 3]`、`['a', 'b', 'c']`（字符串在容器内带单引号）。
- 函数统一签名 `V f(V env, V self, V a0, V a1, V a2, V rest)`：闭包靠 `env` 传捕获表，方法靠 `self` 绑对象，第 4 个及以后的实参打包成 `rest` 列表再在函数头解包。
- `try / catch / finally` 的三条路径都正确：正常结束跑 `finally`，`catch` 命中跑 `finally`，**没有匹配的 `catch` 时先跑 `finally` 再原样上抛**。

## 尚未支持

- 模块的可见性校验（`export` 只记录不强制）
- 跨模块继承父类、模块内 `class` 的跨文件引用
- 带 `{}` 的 `if…{…} else {…}` 同行写法（else 会丢，写多行即可）
- 关键字实参与 `*args`/`**kwargs`

## 自举结果（纯 Impor，无 Python）

| 层 | 怎么来的 | 产物 |
| --- | --- | --- |
| 种子 | `build\imcc.exe`（当前版本；含 FFI 之前的版本留档为 `build\imcc_preffi.exe` 428,544 B，最早的 Python 起步版为 `build\imcc_pyseed.exe` 944,640 B） | 456,704 B |
| L2 | **种子编 `imcc.impor`** → tcc | `build\imcc2.exe`（456,704 B） |
| L3 | **L2 编 `imcc.impor`** → tcc | `build\imcc3.exe`（456,704 B） |
| L4 | **L3 编 `imcc.impor`** → tcc | `build\imcc4.exe`（456,704 B） |

C2 == C3（SHA256 相同）、imcc3 == imcc4（字节相同）→ **真不动点成立**。`bootstrap.ps1` 现在每一步都检查退出码，
再也不会出现"编译失败还打印达成"的假绿。

## 验证

- 自测：`t0`(print/算术) `t1`(10 万累加+fib) `t2`(100 万 while) `t3`(字符串/类型) `t4`(break/continue/elif/幂)
  `t5e`(多分支 elif) `t6`(list/dict/下标/遍历/单行花括号/strsplit) 全部输出正确。
- 仓库用例：`c1_basic` `c2_func` `c3_loop` `c4_container` `c5_string` `c7_slice` `c8_class` `c9_try`
  `c10_import` `c11_closure` `c12_mod` `c14_set`（Python 参考还在时 12/12 逐字 PASS）。
  `c6_num` 仅 `-3 + 1` 一处（参考算 -4，imcc 算 -2）。
  `c13_pkg` / `c15_dotted` 参考实现本身报 `ModuleNotFound` / `AttributeError`，不计入。
- **无 Python 后的复核**：改用自举解释器 `build\iinterp.exe` 当参考，9 个用例逐字一致；
  `c10_import` / `c12_mod` / `c14_set` 是 iinterp 不支持模块与 set 导致的，imcc 输出与历史 PASS 记录一致。
- 增强用例 `t7b`（enum、5 参/4 参函数、闭包 `vcall3+rest`、`catch` 不匹配时 finally 先跑）逐字 PASS。
- **FFI 实测**（`ffi_demo.impor`）：`GetSystemMetrics(0)=1536`、`GetModuleHandleA(NULL)=4194304`（exe 基址）、
  `ffi_alloc`+`ffi_write_str_at`+`ffi_read_str_at` 往返 `hello ffi`、`GetTickCount` 无参调用、`Sleep(100)` 走 `void` 分支，全部正确。
- **零回归**：22 个用例（`cases\` 全部 + `t7b`）用「加 FFI 前 / 加 FFI 后」两版编译器各编一遍再运行，输出**逐字节相同**。

## 剥离 Python 时修掉的三个坑

1. **`uoff` 的字符边界**：老实现按"每字节都检查 `j==ci`"，遇到 3 字节的中文会返回字符中间字节，
   `strcut` 于是切出半个汉字。表现是自举产物编任何"中文出现在括号里"的源码都报 `缺少 )`（字符串扫描吞掉右括号）。
   改成只在 UTF-8 首字节上判断边界后，中文标识符/字符串全部正常（`c5_string` 含 `print(中文, len(中文))`）。
2. **`emit_mk` 里写死的 `vcall3(ti, a0, a1, a2)`**：签名扩到 6 参后这行漏改，`new Dog("wangcai")` 编出的 C 报
   `too few arguments`。补上 `vnull()`。
3. **`self` 别名**：参数位改名 `__self` 后方法体里 `self.x` 仍生成 `x_self`，C 报 `'x_self' undeclared`。
   函数头统一补一行 `V x_self = __self;`。

> 这三处都是"用 Python 侧编出来的 L1 能过、用 imcc 自己编出来的二进制过不了"的差别，之前的假不动点把它们全掩盖了。

## 值模型

生成的 C 自带 `V`（`t` 标签 + `i/f/s/p`）+ `AL`（列表动态数组）+ `DM`（字典键值数组）。
新增 `T_FN`：函数指针进全局表 `vfns[]`，`V.i` 存下标；闭包 = `{"@f": fnval, "@e": 捕获字典}`，
方法 = `{"@f": fnval, "@self": 对象}`，构造器 `mk_X` 用 `vbind` / `vbind_if` 把方法塞进对象字典。
异常用 `jmp_buf` 栈（`vjbs[64]`、`vjn`），`vraise` 走 `longjmp`。
字符串 `malloc` 不回收（一次性编译足够；长效循环会漏，后续加 arena）。字典线性查找，键按 `vtostr` 归一。

## 两个硬约束

- imcc 不自己调 tcc：原生 32 位产物里 `system()` 必崩（`0xC0000005`），只写 `.c` 并打印 `OK <cfile> <exe>`，编译交给 `imcc.ps1`。
- 生成的 C 是 32 位干净的：64 位 tcc 会因指针/int 混用编不过（ctrans 的老问题），imcc 全程按 32 位写。


## TUI 编辑器（纯 Impor，零 Python）

`build\tui_editor.exe`（**393,728 B**）是这套语言第一个"自己写自己"的应用：不用 Python、不用第三方库、不用 VT 序列，源码全在两个 `.impor` 里，改完用 imcc 重编即可。

| 文件 | 作用 |
| --- | --- |
| `selfhost\imcc\editor_core.impor`（约 1500 行） | 主体：缓冲区、光标、编辑、撤销/重做、查找替换、高亮、括号匹配、文件对话框、鼠标、编译运行、逐帧渲染 |
| `selfhost\imcc\tui_editor.impor`（2 行） | 入口：`import editor_core` + `editor_core.run_editor()` |

改完源码重编（两步，约 3 秒）：

```
.\build\imcc.exe selfhost\imcc\tui_editor.impor -o build\tui_editor.exe
impor\tcc\win32\tcc.exe selfhost\imcc\tui_editor.imcc.c -o build\tui_editor.exe
```

启动：双击仓库根目录的 **`ImporTUI编辑器.bat`**，或者 `ImporTUI编辑器.bat 目标.impor` 直接带文件打开。

### 功能

| 功能 | 键 | 说明 |
| --- | --- | --- |
| 语法高亮 | 自动 | 关键字亮青、字符串亮黄、注释暗灰、数字亮紫、内建函数亮绿 |
| 撤销 / 重做 | `Ctrl+Z` / `Ctrl+Y` | 每步编辑前压全文快照，最多 200 步；连续打字 0.7 秒内合并成一步。撤销过的步骤进重做栈，重做再推回撤销栈，两边都不丢 |
| 查找 | `Ctrl+F` / `F3` / `Shift+F3` | 所有命中染蓝底反白，F3 循环（跑到末尾自动回绕），Shift+F3 反向 |
| 大小写开关 | `F2` | 在"区分 / 不区分"之间切换，状态栏右侧显示 `[Aa]`（区分）或 `[aa]`（不区分） |
| 替换 | `Ctrl+H` | 先输查找串再输替换串，然后 Y 替换 / N 跳过 / A 全部 / ESC 结束 |
| 文件对话框 | `Ctrl+O` | 列当前目录（`[D]` 是文件夹），Enter 进入/打开，`..` 回上级，Esc 取消 |
| 另存为 | `Ctrl+W` | 同一个目录面板 + 底部文件名输入框，回车即存；输入带盘符的完整路径可直接跳出当前目录 |
| 括号匹配 | 自动 | 光标在 `( ) [ ] { }` 上或紧邻时，配对的两个括号一起反色，跨行也能找到，扫描上限 4000 字符 |
| 自动缩进 | `Enter` | 新行沿用当前行的行首空格；光标停在缩进之后 |
| 反向缩进 | `Shift+Tab` | 当前行退掉最多 4 个行首空格 |
| 整行删除 | `Ctrl+D` | 删掉光标所在整行，光标落到下一行行首 |
| 鼠标 | 自动 | 左键点文本区定位光标，滚轮上下滚 3 行，对话框里单击选中、双击打开 |
| 保存 | `Ctrl+S` | 写回当前文件名 |
| 编译 / 运行 | `Ctrl+R` / `F5` | imcc → tcc，日志全屏显示；F5 同步运行刚编出的 exe |
| 跳行 / 帮助 / 退出 | `Ctrl+G` / `F1` / `Ctrl+Q` | 方向键、Home/End/PgUp/PgDn/Del 全通 |

### 实现要点（都是踩出来的）

- **输入换成 `ReadConsoleInputA`**：键盘和鼠标在同一个事件队列里，各读各的不会互相吞键。中文由事件里的 `uChar`（UTF-16）直接转 UTF-8，中文输入法可以正常出字。
- **用 `CONIN$` / `CONOUT$` 而不是 `GetStdHandle`**：从 IDE、管道或某些启动器拉起时，std 句柄可能指向管道，`ReadConsoleInput` 直接失败。打开这两个设备名拿到的才是真控制台；进程完全没有控制台时用 `AllocConsole` 自己开一个。
- **用窗口矩形（`srWindow`）而不是缓冲区尺寸**：Windows Terminal 的缓冲区高 9001 行，拿它当屏幕会把状态栏画到看不见的地方。所有绘制坐标都要加 `(left, top)` 偏移，且每帧重读一次，窗口拉伸也能跟上。
- **`ffi_ptradd` 是必需的**：`INPUT_RECORD` 是 20 字节结构（EventType 在 0、按键字段在 4/8/12/16），没有指针偏移内建根本取不出字段。imcc 为此新增了这个内建。
- **高亮靠"先写字符、再刷属性"**：`WriteConsoleOutputCharacterW` 只改字符，颜色用 `FillConsoleOutputAttribute` 按段覆盖；找不到 token 时整行刷默认 7，避免上一帧的颜色残留。
- **撤销/重做存"全文快照"而不是逆操作**：每步 `cy|cx|整篇文本` 压栈，撤销就是重新切行，简单且不会因为行号漂移算错；重做把当前状态压回撤销栈，两个栈严格互斥（新编辑清空重做栈）。
- **查找大小写用 `lower()` 统一到小写再比**：不区分大小写时把整行和查找串都过一遍 `lower()`，再用 `match_at` 做位置对齐，这样大小写开关不用重写四份查找逻辑。
- **括号匹配是逐行扫计数**：`(`/`[`/`{` 向右加深度、遇配对减一，深度归零即配对；反向括号从光标处向左扫、跨行时接着上一行行尾。为了不被病态文件拖死，扫描量硬上限 4000 字符。
- **emoji 宽度单独算**：`cw_of` 把 emoji 区段（≥ 0x1F000 等）和 CJK 都记 2 列，组合附加符（0x300–0x36F 等）记 0 列，光标列就是用这个函数算出来的宽度，不会和屏幕错位。
- **编译仍然走 `WinExec` + bat + 轮询 `~~DONE~~`**：32 位产物里 `system()` 必崩。

### 自测模式（不需要人按键）

| 参数 | 作用 |
| --- | --- |
| `--check` | 打开/插入/退格/删除/保存/渲染一帧 |
| `--check2` | 撤销、查找前后跳、高亮、列目录、伪造鼠标、键盘解析 |
| `--check3` | 重做、括号匹配（内层/外层/反查）、自动缩进、反向缩进、整行删除、大小写查找、emoji 宽度 |
| `--keys` | 自己 `WriteConsoleInputA` 投递按键与鼠标，走完整 getkey 链路 |
| `--demo` | 渲染后 `ReadConsoleOutputCharacterW` / `ReadConsoleOutputAttribute` 读回屏幕字符和颜色，验证高亮与对话框真的画上去了 |
| `--buildcheck` | 真调 imcc+tcc 编译一个文件 |
| `--dump` | 把一帧的文字布局打成文本 |

### 已知限制

没有代码折叠、没有多光标/列编辑；查找不支持正则、不跨行；替换是逐行匹配；`Ctrl+C` 因为是原始输入模式不会杀进程，退出请用 `Ctrl+Q`；emoji 宽度是估算表，个别冷门符号仍可能偏一列；对话框没有系统"另存为"外观，只是自绘面板加文件名输入框。
