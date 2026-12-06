# 系统语言 · S3：`--freestanding`（裸机档）

## 0. 结论（两刀都已验收）

1. **体积压进 8 KB**：`exit(42)` 程序 **5,024 字节**，能打印的程序 **5,200 字节**，门槛写进测试（≥8192 字节即判失败）。
2. **能打印第一行字**：裸机档接上 `write` 系统调用后，`print("Hello, freestanding Impor.")` 与 `print(42)` 在真 Linux 上逐字节正确、`rc=0`。

```
$ ./s3_say.elf; echo "rc=$?"
Hello, freestanding Impor.
42
rc=0
```

门禁 **16 / 16**（13 个老用例 + `s3_free42` + `s3_say` + 负用例 `s3_fs_nolist`），在 Debian 6.6.95 x86-64 上真跑。

---

## 1. 体积：为什么原来是 20,832，现在是 5,024

不是代码变小了，是**填充没了**。

原布局把 `.text`/`.rodata`/`.data` 各按 0x1000 对齐、各占一个 PT_LOAD，内容只有 4,339 字节却要补 12 KB 页填充。这样做是为了 W^X（代码不可写、数据不可执行），普通程序就该这么做。

裸机档不需要 W^X——它需要的是**一个能被引导器直接丢进内存的紧凑映像**。所以新增 `link_elf(..., compact=True)`：

| | 默认三段 | 紧凑单段 |
| --- | --- | --- |
| 程序头数量 | 3 | 1 |
| 段权限 | R+X / R / R+W | R+W+X 一整块 |
| 段内对齐 | 0x1000 | 16（.text）/ 8（.rodata、.data） |
| `exit(42)` 产物 | 20,832 B | **5,024 B** |
| 打印程序产物 | — | **5,200 B** |

取证（`readelf -lW s3_say.elf`）：

```
There is 1 program header, starting at offset 64
  LOAD  0x000000  0x400000  0x400000  0x0012f0  0x0012f0  RWE  0x1000
```

节区地址仍满足**虚拟地址 = 文件偏移 + 0x400000**，所有 RIP 相对寻址的符号回填逻辑一行没动——变的只有"段怎么摆"。

代价讲清楚：单段 RWX 意味着任何可写数据都可执行。裸机档可接受（本来就没有 MMU 保护，S5 上页表后才谈得上 W^X），用户态程序不可接受，所以默认三段保持原样，只有 `--freestanding` 走紧凑模式。

---

## 2. 打印：最小可用的三件运行时

裸机档现在有且只有三个运行时例程，全部只用栈、不碰堆：

| 例程 | 作用 | 依赖 |
| --- | --- | --- |
| `__rt_write` | `write(1, buf, len)`，系统调用号 1 | 无 |
| `__rt_strlen` | 逐字节找 `\0` | 无 |
| `__rt_int_to_str` | 栈上十进制转字符串（含负号） | `div`，无堆 |

`print("...")` 走 strlen + write；`print(42)` 走 int_to_str（写到调用者栈帧里的 intbuf）+ write。**没有一处 malloc，也没有一处 GC。**

顺带验证：`"a"+"b"` 这种字面量拼接在编译期就折叠成常量，裸机档直接能跑（实测输出 `ab`）；真正的运行时拼接需要堆，属于下一步。

体积账（`size`）：

```
   text    data     bss     dec
    493    4216       0    4709   s3_say.elf
    314    4216       0    4530   s3_free42.elf
```

4,216 的 data 全是 GC 全局区 `G_SYM`（含行号槽）。这个槽裸机档其实用不上，但缩它有越界写风险，暂不动——想再省 4 KB 得先证明没有代码路径会写它，那是独立一件事。

---

## 3. 边界：现在写不了的会明确说出来

裸机档没有堆，所以 `list`/`dict`/类实例/运行时字符串拼接都编不出来。以前这会掉成一句内部错误（`ValueError: 未定义符号: __rt_list_new`），现在是：

```
impor: 运行错误: BackendError: 裸机档没有运行时，用不到 __rt_list_new；
这条程序需要堆或 GC（list/dict/类实例/字符串拼接超出编译期折叠范围都属于这一类）。
`impor run` 或普通 `--elf` 可跑。 [E1099]
```

这条也进了门禁（`s3_fs_nolist`：负用例，要求构建失败且错误含指定子串）。**能力缺口的报错必须是设计语言的一部分，不能是漏出来的异常。**

---

## 4. 验收表

| 项 | 判据 | 结果 |
| --- | --- | --- |
| 文件体积 | < 8192 B（测试硬门槛） | 5,024 / 5,200 B ✅ |
| 段结构 | 单 PT_LOAD、无 INTERP/DYNAMIC | ✅ |
| 入口 | `_start`，不经 CRT | ✅ |
| 退出码 | `exit(42)` → 42 | ✅ |
| 输出 | stdout 逐字节等于期望 | ✅ |
| 溢出检查仍在 | `INT64_MAX+1` → rc=1（无消息） | ✅ |
| 越界能力 | 用到堆/GC 时构建期明确拒绝 | ✅ |
| 普通 `--elf` 无回归 | 仍 3 段、W^X | ✅ |

---

## 5. 复跑

```bash
python3 tests/sys/run_elf_tests.py --keep

python3 Impor.py native build tests/sys/s3_say.impor --freestanding -o /tmp/say.elf
size /tmp/say.elf && readelf -lW /tmp/say.elf && /tmp/say.elf; echo "rc=$?"
```

---

## 6. 下一刀

S4 `std.os` 按这个顺序长：`write`（已有）→ `read` → `open/close` → `mmap` → `exit` 分组。有了 `read`/`open`，裸机档才谈得上"加载一个文件"；有了 `mmap`，`alloc` 在裸机档才有意义，S5 的页表才接得上。