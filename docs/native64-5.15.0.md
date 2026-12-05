# Native64 5.15.0：从「内核自举」到「完全自举」

版本：5.14.0 → 5.15.0
发布日期：2026-12-03
范围：纯 `.impor`（工程内零 `.py`），不动 C 源，不新增语法糖（v3.5 语法冻结仍然有效）

> 一句话结论：`n64c.exe` 已换成由**自己编译出来的自己**（`s8_gen2`，256000 字节，
> SHA 前缀 `D0F142F43BBA`），三代构建字节一致；conformance 100/100；
> 生态三件命令行工具（`ipm`/`itest`/`iedit`）全部用 Impor 写并由 `n64c` 编译。

## 1. 浮点（新增）

- 字面量：`3.14`、`0.5` 由词法层原样识别（`CN~dst~F~文本`）。
- 编译器源码里不出现浮点常量：`3.14` 在 codegen 侧拆成 `mov_imm32` + `cvtsi2sd` + `divsd`
  （10^n 同样由整数构造），double 位型恰好 8 字节，走和整数一样的栈槽，ABI 不变。
- 运算：`+ - * /` 任一侧是 `f` 就走 SSE（`addsd/subsd/mulsd/divsd`）；比较走
  `comisd` + `setcc`（`jb/ja/jbe/jae`）。
- 打印：`__rt_ftoa` —— 符号位处理负数、整数位复用 `__rt_int_to_str`、
  小数最多 6 位后裁尾零、小数全零补 `.0`。所以 `3.0` 打印成 `3.0`，`1.5` 打印成 `1.5`。
- **语义变更（必须知道）**：`/` 是浮点除法。`7 / 2` 得 `3.5`，不再得 `3`；
  要整除写 `//`。这一条会改变历史脚本的行为，是本次唯一的破坏性变更。

## 2. 语法层（补齐 `for` / `switch` / `struct` / `enum` / `class`）

- `for i in range(n)`：内联展开成 `list_new` + 索引 `while`，不引入新的 NIR 指令。
- `print(a, b, c)`：多参以单空格分隔，末尾自动换行（`PRW` 链 + `PN`）。
- `struct`：`var 字段 = 默认值`，`new T(a, b)` 展开成列表构造，`p.x` 读、`set p.x = v` 写。
- `enum`：花括号式与块式两种形态，支持 `= 5` 显式取值与自动递增；`Color.RED` 在解析期折叠成整数常量。
- `match` / `case` / `default`：`case 常量` 比较跳转，`case v` 视作绑定（把受检值落进 `v`）。
- `switch`：与 `match` 同义（同一实现，关键字别名）。
- `class`：字段同 `struct`，`def` 成员编译成顶层函数 `Class_method`，`self` 为第一参数；
  `obj.m(args)` 在解析期定成 `CL~dst~Class_m~obj~args`。方法体内 `self` 的静态类型由解析器登记，
  因此 `self.x` 能命中字段表（这是本轮踩过的坑：早期版本 `self.x` 退化成「self 本身」）。
- `type(x)`：解析期按静态类型折叠成字符串（`int`/`float`/`string`/`bool`/`list`/`dict`）。

## 3. `import` 与模块解析（新增）

- `import "相对路径"` 在词法之前做**文本包含式**展开：相对当前文件目录解析，递归深度上限 8。
- 缺文件 `exit 5`；`import` 语法不合法 `exit 6`。
- 没有符号隔离、没有循环依赖检测 —— 同名函数重复定义会编译失败，这是已知边界。
- 典型用法见 `conformance` 外的实测：`app.impor`（`import "lib.impor"` + `import "math.impor"`）
  输出 `720 / hello, Impor / 1.0`；嵌套 import 同样工作。

## 4. 诊断输出（新增）

统一格式：`error: line N: 原因`（词法/语法）或 `error: 原因`（语义/链接），并按下表退出：

| 退出码 | 含义 |
| --- | --- |
| 0 | 成功 |
| 2 | 词法/语法错误（带行号） |
| 3 | 语义错误（未定义函数） |
| 4 | 代码生成得到空镜像 |
| 5 | 无法打开源文件（含 import 目标缺失） |
| 6 | import 语句语法错误 |
| 9 | `list_get` 越界（运行时） |

行号来自词法层 `g_line`/`tline`，parser 用 `perr(msg, code)` 统一出口。

## 5. 生态三件（`tools/native`，全部 Impor 写、Impor 编译）

| 工具 | 作用 | 用法 |
| --- | --- | --- |
| `ipm` | 包管理：清单 `impor.pkg`（`name=`/`version=`/`dep=alias\|path`） | `ipm init <name>` / `ipm add <alias> <path>` / `ipm list` / `ipm build <cc> <entry> <out>` |
| `itest` | 测试驱动：清单每行 `case.impor\|expected.txt` | `itest <n64c.exe> <tests.list>`，全过 0，有失败 1 |
| `iedit` | 命令行编辑器：`show`/`append`/`insert`/`set`/`del`/`find`，行号越界 2 | `iedit <file> show` 等 |

支撑件 `_text.impor`（`contains_str`/`index_of`/`trim`/`split_lines`/`join_lines`/`pad_left`/`str_eq`）。

`itest` 比对前会逐行 `trim`，因此 CRLF 与行尾空格差异不算失败；失败时打印首个差异行的 got/want。

**未兑现的一项（如实说明）**：GUI 版 `Impor编辑器.exe` 仍是 PyInstaller 打包（内嵌 CPython）。
命令行编辑器 `iedit` 是本轮用 Impor 重写的；GUI 编辑器要用 Impor 重写还缺一套窗口/绘图绑定，
不在本轮范围内，也没有把它当作已完成。

## 6. 运行时补强（为上面的功能服务）

- `fileexists` / `filewrite` / `filemv` / `system` / `fileread`：文件 IO 与外部命令。
- `runwait(cmdline)`：`CreateProcessA` + `WaitForSingleObject` + `GetExitCodeProcess`，返回子进程退出码。
  踩坑记录：帧必须 16 字节对齐，`STARTUPINFOA` 与栈传参区不能重叠，否则 `0xC0000005`。

## 7. 自举不动点（验收证据）

| 代 | 文件 | 字节 | SHA 前缀 |
| --- | --- | --- | --- |
| gen1 | `n64c_s8.exe`（旧代 s7 编 merged） | 255488 | — |
| gen2 | `s8_gen2.exe` | 256000 | `D0F142F43BBA` |
| gen3 | `s8_gen3.exe` | 256000 | `D0F142F43BBA` |

`n64c.exe` 已替换为 `s8_gen2.exe`，旧 189440 版保留为 `n64c_legacy_189440.exe`。
`n64c.exe` 自测：conformance **100/100**；class/switch 用例输出 `25 / 41 / 4 / four / five`；
import 用例 `720 / hello, Impor / 1.0`；`runwait` 用例 `before / 4 / after`；
语法错误 rc=2、未定义函数 rc=3、缺文件 rc=5。
