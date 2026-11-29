# RFC 0011：SSA 静态单赋值与机器无关优化——SCCP / CSE / 复制传播

## 1. 为什么要改

5.7.0 之前 Impor 已是货真价实的优化编译器：独立三地址 IR、CFG、活跃变量、线性扫描
寄存器分配，以及内联 / 常量折叠 / 复制传播 / 窥孔 / DCE / 循环展开 / LICM 等线性
pass，整体优化深度约 -O0~-O1。但这些 pass 都直接作用于「内存型 LOAD/STORE 线性
body」，缺少一个统一的静态单赋值承载层，因此无法稳健实现：

- **跨块稀疏条件常量传播（SCCP）**：线性 pass 难以同时利用「常量格」与「可达边」，
  死分支裁剪与不可达块删除容易误伤。
- **公共子表达式消除（CSE）**：同一表达式在不同路径重复计算时，需要按支配关系判断
  「可用表达式」，线性 IR 上无法可靠表达。
- 后续的强度削弱、全局值编号等机器无关优化同样以 SSA 为前提。

对标竞品 XLang：读码确认其 `optimizeProgm` 为恒等函数（`id`）、Liveness 模块无任何
import（未接线）、x64 后端采用全栈式 `localOffsets` 且无寄存器复用——属「蓝图大、
前端扎实、后端优化施工中」。本 RFC 让 Impor 在优化深度上实质领先。

硬约束遵循 v3.5 语法冻结：**SSA 纯属编译器内部改造，不新增关键字、不新增同义写法、
不改变任何语言表面语义。**

## 2. 变更内容

全部为后端内部模块与 pass，不改变语言语法、不新增公开 API：

- 新增 `impor/ssa.py`，提供「线性 body ↔ SSA」双向转换与 SSA 上的优化：
  - **SSA 构建（Cytron 经典算法）**：CFG（含 pred/succ）、直接支配 idom
    （Cooper-Harvey-Kennedy 迭代算法）、支配树、支配边界 DF、剪枝 φ 插入（用
    `optc.liveness` 的 live_in 过滤，只在真正活跃处插 φ）、沿支配树重命名（版本栈）。
  - **out-of-SSA**：临界边拆分、name map、φ 降为线性 MOVE 并在终结 JUMP 前线性化。
  - **SCCP**：Wegman-Zadeck 双 worklist（CFG 边 + SSA 指令），同时完成常量传播、
    可折叠条件分支的死边裁剪、不可达块删除。
  - **复制传播 copy_propagate**：把 LOAD/MOVE 经 repl 链归一，为 CSE 提供相同签名。
  - **CSE**：沿支配树对纯 BINOP/UNOP 去重，复用支配路径上已算过的可用值。
- `impor/irop.py` 的 `optimize_module` 接入带 gate 的 SSA 段，默认随 `ir.evaluate`
  与各后端优化开启。
- 删除/改名的公开项：无。
- 受影响的错误码：不新增；子集外能力仍由后端 precheck 以带位置的错误干净拒绝。

## 3. 关键设计

### 3.1 entry 块即循环头：保留键 -1 与入口 MOVE 外置

当函数第一个语句就是 `while/for` 时，循环头 LABEL 落在 entry 块（index 0），函数入口
这个隐式前驱不体现在 CFG 的 pred 里，entry 块只有回边一条显式前驱。这带来两个必须
专门处理的问题：

1. **φ 必须插入**：`_dom_frontier` 不能再用 `len(pred)>=2` 前置过滤，否则 entry 循环
   头被排除在汇合点外，回边后循环变量无法合并，循环条件一直用旧参数值，表现为死循环。
   现改为仅跳过 `idom is None` 的不可达块，对所有块沿 idom 计算支配边界。
2. **φ 缺入口操作数**：没有任何前驱块会为 entry 的 φ 填「函数入口初始值」。重命名时
   对 entry 块 φ 用保留键 `-1`，在建立 φ 新版本前取栈顶（参数 version 0 或循环前
   定义）记录为入口操作数，使 φ 拥有 `-1` 与回边两个来源。SCCP 的 `visit_phi` 对
   entry 块额外纳入 `-1` 操作数；SCCP 初始化时还必须显式 visit entry 的 φ，否则它停
   在 TOP，依赖它的循环条件链全为 TOP，JIF 因 TOP 不加边，循环体被误判不可达而整段
   删除。

out-of-SSA 时，入口操作数对应的 MOVE 必须输出在**循环头 LABEL 之前（循环外）**，只在
函数进入时执行一次；回边 JUMP 指向循环头 LABEL，不会回到这些 MOVE。若把入口 MOVE 放进
循环头块，每次回边都会把循环变量重置为参数初始值，再次形成死循环。`-1` 键在 SCCP 清理
与 `_compact_indices` 重编号时保持 `-1`，不被 live_idx 过滤、不被块索引重映射。

### 3.2 非局部名字不参与函数内重命名

重命名不能假设「所有字符串操作数都是函数内局部变量」。`_is_local_var` 判定一个名字
可重命名，必须同时满足：是 `str`、不在 `optc.KNOWN_GLOBALS`（True/False/None/nil）、
不以 `__enum_` 开头（枚举常量在 SSA 之后才由 inline_enum_constants 内联）、不在模块级
函数名集合（如 `apply(twice, x)` 里作为值传递的 `twice`）。`function_to_ssa` 接收
`nonlocal_names`（irop 传入 `{fn.name for fn in targets}`），这些名字原样保留，待后续
pass 内联或解析。

### 3.3 ITER_NEXT 的隐式边

`build_cfg` 不把 ITER_NEXT 当块终结，但运行时它在迭代耗尽时跳到结束标签。SCCP 以
`add_block_successors` 作为控制流边的唯一权威入口，必须在块内扫描 ITER_NEXT 并补一条到
结束标签块的边（静态 CFG 同样补 pred/succ），否则结束块在 SCCP 里无入边被当不可达
删除而 KeyError。SCCP 删块后，清理 pred/succ 时还要同步剔除 φ 对已删前驱的操作数，
否则 `_compact_indices` 的 old_to_new 找不到已删块索引。

### 3.4 STORE 保留原 op，不被改写为 CONST

SCCP 改写阶段对「常量 dst 定义」统一降为 CONST，但 `_dead_body` 只删 CONST/MOVE、不删
STORE。用户变量声明（如 `var x = 42`）的 STORE 若被改成 CONST，未使用的 x 会被 DCE 当
死临时值删除，破坏变量绑定及类型推断对原变量名的依赖。因此 SCCP 对 STORE 保留原 op：
STORE 是建立变量绑定的语义动作，不是纯临时计算。

### 3.5 SSA 安全 gate

只有后端真正能编译、且 SSA 图能正确表达的 18 个 op（`SSA_SAFE_OPS`：optc 12 个 +
native64 容器 6 个）才进入 SSA。`is_ssa_safe` 对含集合外 op（DICT/TOSTR/CONCAT/SLICE/
ASSERT/OOP/异常控制流等）或含 `mode=="global"` STORE 的函数返回 False；irop 对不安全
函数直接跳过 SSA，保留线性优化结果，交给后端自己的 precheck 拒绝或处理，避免异常/全局
结构被函数内版本栈错误表达。

## 4. 影响谁

- 已有脚本：纯内部改造，默认 `run` 的可观察行为与输出不变；不新增语法、无语法糖。
- 各后端：optc/native64 接收的仍是同构线性 Instr，只是经 SSA 优化后冗余更少；子集外
  能力继续由后端 precheck 带位置拒绝，不静默改语义、不写 crash.log。
- 编辑器 / LSP / 文档：不涉及交互路径；能力矩阵与本 RFC 同步，便携版 hiddenimports
  已含 `ssa` 模块。

## 5. 兼容与迁移

- 无破坏性变更，无旧写法需要迁移，无弃用期。
- SSA 往返保持语义：多次往返稳定（重复构建不产生额外变化），与解释器逐行/逐字节对拍。

## 6. 验收

- [x] `tests/test_ssa.py` 14 用例全绿（构建 / 往返 / native 对拍 / 临界边 / SCCP /
      CSE，含重复往返稳定性）。
- [x] 核心后端 7 模块 121 用例全绿（ssa/ir/optc/native64/native_gc/vm/elf64）。
- [x] 语义/模糊/核心语言 228 用例全绿（2 skip）；v47-v53 共 92 用例全绿。
- [x] examples 批量对拍：可编译程序与解释器逐字节一致，0 mismatch、0 崩溃。
- [x] `demo_11_gcd_lcm` entry 循环头死循环修复：gcd(48,36)=12、lcm(4,6)=12。
- [x] 历史模块的其余失败在 SSA 前全绿树上逐项一致，确认为预存工具链/文案/环境问题，
      非本 RFC 引入。

## 7. 决策记录

- 日期：2026-11-28。
- 结论：采用剪枝 φ + 沿支配树重命名的标准 Cytron SSA；entry 循环头用保留键 -1 并把
  入口 MOVE 外置到循环头 LABEL 之前；SCCP 用 Wegman-Zadeck 双 worklist；不安全函数
  经 gate 跳过而非强行转换。全程不引入新语法、不改变语言表面。
- 已知限制：当前 SSA 优化仅对 `SSA_SAFE_OPS` 覆盖的函数生效，子集外函数保持线性优化
  结果；强度削弱、全局值编号等后续 SSA pass 留待后续 RFC。
