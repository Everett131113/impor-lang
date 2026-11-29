# RFC 0010：Native64 全能力成熟——浮点 / 容器 GC / ELF64 / 调试信息 / 单态化

## 1. 为什么要改

RFC 0009 落地的 Native64 只覆盖**标量过程式核心**：int/bool/str/none、if/while、函数
递归、print，且参数不超过 6 个；浮点、容器、内建调用、for-in 全部在编译期 BackendError
干净拒绝。这使它能证明「纯自足机器码 + PE」可行，却无法承担真实程序。

本 RFC 把 Native64 从「标量验证原型」推进到「可交付的完整原生后端」：补齐 IEEE-754
浮点与数值转换、堆容器与精确 GC、ELF64 多目标、运行期调试信息，并解决泛型擦除在静态
后端上的根本矛盾。语言表面零变化，不新增关键字、不新增语法糖（遵循 v3.5 冻结）。

## 2. 变更内容

- 新增公开项（均为后端内部模块，不改变语言语法）：
  - **浮点 SSE2**：`x64asm` 增加 movsd/算术/比较/转换与 RIP 相对取数；`dtoa_rt` /
    `atod_rt` 为自写机器码的 double↔十进制字符串运行时（多精度整数原语，无 libc）。
  - **栈传参解除 6 参数上限**：参数按 Win64 约定落栈，函数从 rbp 相对偏移读取，
    不再受寄存器个数限制。
  - **内建映射运行时**：`len/int/str/ord/chr/div/range` 映射到 `heap_rt` /
    `builtin_rt` 的机器码例程；`div(a,b)` 为 floor 语义整数整除，`%` 同步修正为
    floor 取模（与解释器 Python 语义一致）。
  - **容器与 GC**：`heap_rt` 实现 list/str/迭代器的堆分配与标记-清除 GC，
    支持 LIST/INDEX/SETINDEX/CALLMETHOD/ITER/ITER_NEXT。
  - **ELF64**：`elf64` 产出静态 ET_EXEC（无动态链接器/libc/PLT/GOT），同一 IR
    双目标；CLI 增加 `--elf/--linux`。
  - **调试信息**：当前行号全局槽 `G_LINE`，abort 读取并打印「运行错误（第 N 行）：
    消息」；除零在 idiv 前 test/je 落入带行号的 trap。
  - **单态化**：`monomorphize` 按调用点实参类型为函数生成特化副本。
- 删除/改名的公开项：无。
- 受影响的错误码：复用 `BackendError` 与运行时 abort，不新增错误码。

## 3. 关键设计

### 3.1 调试信息：当前行号全局槽

不依赖 DWARF 等平台相关调试段，采用纯整数、PE/ELF 双平台可靠的方案：`G_SYM` 内开辟
`G_LINE` 槽，函数体在行号变化时 `mov dword [G_LINE], imm32`；`__rt_abort` 读取该槽，
有行号则先输出「运行错误（第 N 行）：」再写原始消息。整数除零在 `idiv` 前 `test`
除数并 `je __rt_divzero_trap`；浮点 `/` 除零按 IEEE-754 得 Inf/NaN，不 trap。

### 3.2 枚举常量编译期内联

无载荷枚举在 parser 脱糖为 `__main__` 的全局 `__enum_类型_成员 = Num`。Native64 没有
跨函数全局变量槽（变量按函数局部栈/寄存器分配），独立函数无法访问 `__main__` 帧里的
枚举值。枚举本是编译期常量，故 `inline_enum_constants` 从 main 提取常量映射，把所有
**使用位置**（跳过 dst 定义点）上的枚举名替换为 `Lit`，而非运行期跨帧访问。

### 3.3 泛型单态化

泛型采用运行期擦除：一份共享函数被不同类型调用。静态后端上参数/返回无法用单一类型
统一——调用方按实参类型决定参数落 GPR 还是 XMM，被调方按形参类型（不动点 merge 后
可能是 float/unknown）期望另一位置，二者不一致即算错。

`monomorphize` 迭代到不动点：每轮先 `infer_types` 拿到各调用点实参的准确类型，为新
出现的 `(函数, 实参类型签名)` 克隆特化函数（命名 `base__i/f/s/...`），并把调用点
callee 指向特化名；特化函数内部的调用在下一轮 infer 后继续展开，直到无新特化，最后
删除不再被引用的原始函数。特化后各副本参数/返回类型与调用点完全一致，输出与解释器
逐字节相同。

### 3.4 dtoa 栈布局

多精度原语从 rdi 向**高地址**写 N 个 u64。栈分配必须让数组块向高地址增长且不覆盖
callee-saved 保存区：`Layout` 设 `SAVE_BOUND=-48`，cursor 从 rbp-48 向下分配，
`take` 返回块的**低地址**，元素 `R[i] = sym + i*8`，最高元素仍在 SAVE_BOUND 之下，
不再覆盖保存的 rbx/r12。

## 4. 影响谁

- 已有脚本：纯后端增强，默认 `run` 行为不变；显式 `native build/run` 才走该后端。
- 其他后端：不改动其代码路径；与解释器逐字节对拍保证语义一致。
- 编辑器 / LSP / 文档：能力矩阵与 CHANGELOG 同步；便携版 hiddenimports 已含新模块。

## 5. 兼容与迁移

- 无破坏性变更，无旧写法需要迁移。
- 子集外的能力（闭包、class、try/catch、import、部分字符串/文件内建）仍编译期
  BackendError 干净拒绝，引导用户改用 `impor run`，不静默改语义、不写 crash.log。

## 6. 验收

- [x] `tests/test_native64.py` 55 用例全绿（含枚举跨函数、泛型单态化对拍）。
- [x] `test_native_gc` / `test_elf64` / `test_vm` / `test_ir` / `test_optc` 全绿。
- [x] `test_conformance` / `test_impor` / `test_semantic_honesty` /
      `test_v4_backend_parity` / `test_text_builtins` 全绿（2 skip）。
- [x] examples 批量对拍：可编译程序 19/19 与解释器逐字节一致，0 mismatch、0 崩溃。
- [x] `python -m compileall` 通过。

## 7. 决策记录

- 日期：2026-11-27。
- 结论：枚举走编译期内联、泛型走单态化、调试信息走行号全局槽，均不引入平台相关
  调试段或动态类型 tag，保持纯静态、纯自足、双目标一致。
- 已知限制：迭代器复用 TAG_RAW，GC 不递归标记其引用的 list，依赖 for 期间 range
  结果列表仍被栈根引用；若将来在 for 内制造 GC 压力导致 list 被回收，需新增独立
  TAG_ITER 并在标记分支把 `[iter+ITER_LIST]` 推入 mark 栈。ELF64 无 Linux 运行
  环境，当前仅静态校验。
