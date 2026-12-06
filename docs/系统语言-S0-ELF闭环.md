# S0 闭环：Impor 自己发射的 ELF64 在真 Linux 上跑通

> 日期：2026-12-05
> 阶段：系统语言路线 S0（验收门槛）
> 结论：**`impor native build --elf` 从"能生成"升级为"能跑对"**。5 个用例在 Ubuntu x86-64 上 stdout 逐字节正确、退出码正确、产物为静态 ET_EXEC。

## 1. 起点：链路上有三处断点，不是一处

起点是一次失败的构建。全程没有新增语法、没有动解释器语义，只修平台相关缺陷。

| # | 症状 | 根因 | 修法 |
| --- | --- | --- | --- |
| 1 | `ELF 链接期未解析符号: VirtualAlloc` | GC 大对象块（`heap_rt.py` `__lo_path`）与字符串码点表永久块（`builtin_rt.py` `__sc_perm`）无条件 `call_rip("VirtualAlloc")` | 两处改走已有的 `_emit_mem_alloc` / `emit_anon_mmap`，按 target 分派 |
| 2 | `ELF 链接期未解析符号: VirtualFree` | GC 回收大对象时无条件 `VirtualFree` | 新增 `linux_rt.emit_munmap`，Linux 下走 `munmap` 系统调用 |
| 3 | `exit(code)` 与程序结束用 `ExitProcess` | 内建 `exit` 与 `__start` 收尾只认 Windows | Linux 下改 `exit_group` |

三处修完之后，**程序能跑、输出正确、但每次退出都 SIGSEGV**。

## 2. 最贵的一行：exit_group 是 231，不是 233

`impor/linux_rt.py` 里写着 `SYS_EXIT_GROUP = 233`。x86-64 的 `exit_group` 是 **231**；233 不存在，`syscall` 返回 `-ENOSYS` 后继续往下执行，落进数据区，于是表现为"输出全对、退出码 139"。

这条 bug 精确解释了为什么"生成成功"和"能跑"之间必须有一道真机门禁：**它是纯语义错误，任何静态检查、任何字节级自检都发现不了**。修正后四个用例退出码立刻全部正确。

## 3. 验收证据

环境：Linux 6.6.95 / x86-64（Debian 内核），产物由 Windows 侧 `python Impor.py native build X.impor --elf` 生成。

| 用例 | 程序 | stdout | 退出码 | 结论 |
| --- | --- | --- | --- | --- |
| `s0_exit` | `exit(3)` | （空） | 3 | 通过 |
| `s0_hello` | `print("hello")` | `hello` | 0 | 通过 |
| `s0_str` | `"impor" + "!" + str(7)` | `impor!7` | 0 | 通过 |
| `s0_list` | `[1,2,3,4]` + `for` 求和 | `10` | 0 | 通过 |
| `s0_sum` | `while` 累加平方 | `5` | 0 | 通过 |

产物结构（`s0_hello.elf`）：

```text
Type:  EXEC（非 PIE）
ldd:   not a dynamic executable
readelf -d:  There is no dynamic section in this file.
Program Headers: 3 个 PT_LOAD（R E / R / RW），无 PT_INTERP
size:  text 15,404   data 332,096   文件 360,800 字节
```

一个 hello world 15 KB 的代码 + **332 KB 的数据**——这个比例不正常，见下一节。

## 4. 这次暴露出的下一个问题：332 KB 的 .data 全是调试缓冲

`data` 段的构成（`native64.py` 的 `build()`）里，有 10 个常量缓冲无条件写进产物：

```text
__diag 64KB · __trace 32KB · __snap2 32KB · __snap2_r 32KB
__snap2_mem 64KB · __ltrace/__dtrace/__dangling/__freed2/__fbmiss 各 8KB
__miss_buf 4KB
```

合计约 268 KB，全部是诊断与 GC 追踪用的可写区，一个 `print("hello")` 也要带着走。这就是 S3（`--freestanding`）的第一刀：**没有这些缓冲，产物应该落在 20–30 KB，而不是 360 KB**。

不改默认行为（诊断是有效资产），只在"系统档"编译目标下不发射它们，并把 `__diag` 相关写入站点在系统档里编译成空操作。

## 5. 这道门禁怎么复跑

```bash
# Linux / x86-64 上执行（Windows 上会主动跳过）
python tests/sys/run_elf_tests.py
python tests/sys/run_elf_tests.py --keep   # 保留产物给 objdump / gdb
```

每个用例三个文件：`NAME.impor`（源）、`NAME.expect`（期望 stdout，按字节比对）、`NAME.exit`（期望退出码，缺省 0）。四道判据全过才算通过：构建成功、`tools/check_elf.py` 结构验收、stdout 逐字节相同、退出码相同。

CI 已挂：`.github/workflows/elf-s0.yml`，在 `ubuntu-latest` 上跑全部用例，并额外断言每个产物都是静态 `ET_EXEC`、无 `PT_INTERP`、无 `.dynamic`。

## 6. 阶段状态

| 阶段 | 状态 | 说明 |
| --- | --- | --- |
| S0 真机闭环 | **完成** | 5/5 用例通过，CI 常驻 |
| S1 定宽整数 + 固定布局 | **完成第一刀** | 布局（8 字节一槽）+ `sizeof`/`offsetof` + `alloc`/`peek*`/`poke*`/`memzero`/`memcpy`，双目标验证；`new` 原生构造未做，见 `系统语言-S1-内存模型.md` |
| S2 `ptr` + `raw` 块 | **完成两刀** | `raw { }` 边界关住裸内存内建；新增 `elem(base,i,"T")` 按元素步长定位。13 例门禁全绿；`ptr T` 的宽度那一半等 `GETATTR`，见 `系统语言-S2-裸内存边界.md` |
| S3 `--freestanding` | **两刀完成** | 入口 `_start`、无运行时/无 GC/无调试缓冲；紧凑单段布局把产物压到 5,024 B（打印版 5,200 B），真机打印出第一行字，16 例门禁全绿；见 `系统语言-S3-freestanding.md` |
| S4 `std.os` | **完成（14 内建）** | open/read/write/close/stat/stat_size/stat_mode/lseek/mmap_file/mmap_shared/munmap/argc/argv/strlen 全部直通 syscall；共享映射写回落盘核对、裸机档已能当 `cat` 用，21 例门禁全绿；见 `系统语言-S4-std-os.md` |
| S5 加载器 | **完成** | `--base` 基址参数 + `jmp r/m64` + `os_map_at`/`os_mprotect`/`os_jump`；120 行 Impor 写的 ELF64 加载器按 `p_vaddr`/`p_flags` 铺段、手工建栈、跳 `e_entry`，自加载后的段权限与内核装载逐段一致，23 例门禁全绿；见 `系统语言-S5-加载器.md` |
| S6 内核（ring0/内存/调度/中断） | **三条门槛全部跑通，可复现** | 脱离 Linux 用户态，Multiboot v1 + QEMU `-kernel` 直起：`CS=0x08`（RPL=0）+ 自己铺的表生效（`CR3=0x60000`）；自建 PDPT/PD/PT 与帧分配器，4 KB 页可读写、别名映射共享同一帧；自己装 IDT（8/13/14/32），写坏地址不再三重故障而是 `#PF` 打出 `CR2`/`err`；PIC 重映射 + PIT 100 Hz 抢占，`ktask` 全程不让出也能两条流交错推进；5 例裸机门禁全绿，用户态 23 例无回归；无 ring3、无驱动/VFS/进程抽象，见 `系统语言-S6-内核.md` |

口径变化：S3 时"能启动"还很空（没有 `open`/`mmap`，装不进任何东西），S4 补上了 I/O，
S5 补上了装载——现在这份语言真的能把另一个自己写的程序装进内存并跳进去运行。
README 里"不是系统语言"那句可以改成"能装载并运行自己的产物"，但改之前要先把
README 的能力矩阵（`--elf`/`--freestanding`/`--base`/`raw`/`elem`/17 个 `os_*`）一次补齐，
否则又是一句对不上的宣传。这一步留作独立提交，不夹在 S5 里做。
