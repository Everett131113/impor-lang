# 系统语言 · S4：`std.os`（十四个内建，全部落在真实 syscall 上）

## 0. 结论

裸机档（`--freestanding`）现在能打开文件、读写、量大小、定位、映射（私有/共享）、解除映射，并且能收到命令行参数。

| 内建 | syscall | 号 | 返回值 |
| --- | --- | --- | --- |
| `os_open(path, flags, mode)` | open | 2 | fd（失败为负数） |
| `os_read(fd, buf, len)` | read | 0 | 字节数（0 = EOF） |
| `os_write(fd, buf, len)` | write | 1 | 写入字节数 |
| `os_close(fd)` | close | 3 | 0 或负错误码 |
| `os_stat(path, buf)` | stat | 4 | 0 或负错误码（buf 需 144 字节） |
| `os_stat_size(buf)` | — | — | 读 buf+48 |
| `os_stat_mode(buf)` | — | — | 读 buf+24 |
| `os_lseek(fd, offset, whence)` | lseek | 8 | 新位置 |
| `os_mmap_file(fd, len, off)` | mmap | 9 | 地址（MAP_PRIVATE，写不回文件） |
| `os_mmap_shared(fd, len, off)` | mmap | 9 | 地址（MAP_SHARED，写会回文件） |
| `os_munmap(addr, len)` | munmap | 11 | 0 或负错误码 |
| `os_argc()` | — | — | 参数个数（含程序名） |
| `os_argv(i)` | — | — | 第 i 个参数的地址（`\0` 结尾） |
| `os_strlen(p)` | — | — | 裸指针版 strlen |

全部在 `raw { }` 内调用——参数里有裸地址，和 `peek/poke/alloc` 同一类边界。

门禁 **21 / 21** 通过，Debian 6.6.95 x86-64 真跑。

---

## 1. 逐条证据

**读写闭环（`s4_rw`）**：自建文件写 `abc123`、读回逐字节核对 → `6 6 97 51`；`od -c` 显示 `a b c 1 2 3`，跑第二遍仍是 6 字节（`O_TRUNC` 生效）。

**定位 + 量大小 + 私有映射（`s4_map`）**：

```
0     stat 成功
6     量出 6 字节
3     lseek 到第 3 字节后读 3 字节
49    读到 '1'
97    映射区首字节 'a'
51    映射区第 6 字节 '3'
```

后两行没有经过 read，只有地址。

**共享映射写回（`s4_share`）**：

```
97   映射前首字节 'a'
90   从文件重新读，已是 'Z'
1    argc（直接运行无参数）
True argv[0] 非空
```

外部核对落盘内容：`od -c s4_e.txt` → **`Z b c 1 2 3`**。从"改内存"到"磁盘上的字节真的变了"，这条链是完整的——不是"看起来写进去了"。

**`munmap` 的返回值也是真的**（探针）：

```
0     解除合法映射 → 0
-22   对非法地址 8/8 → -EINVAL
```

**参数（`s4_argv`，门禁通过 `.args` 传 `one two`）**：

```
3     argc = 程序名 + 两个参数
one   argv[1] 原样打印
```

---

## 2. 端到端：裸机档已经能当 `cat` 用

把这一堆拼起来，用 20 行 Impor 写一个真程序——收一个路径参数、量大小、映射、吐到 stdout：

```
$ ./mycat.elf /etc/hostname
vefaas-81mtt4af-f9n9jn6xz7-dc9t0203f11vvvhmic9g-sandbox
$ ./mycat.elf /nope
打不开
```

这段代码没有 libc、没有 `printf`、没有 `fopen`：`os_stat` 量大小、`os_open` 拿 fd、`os_mmap_file` 拿地址、`os_write(1, m, n)` 直接吐字节。**这是"能当命令用"和"能跑测试"的分界线。**

---

## 3. 三个技术要点

**（1）寄存器保护。** syscall 参数必须在 `RDI/RSI/RDX/R10/R8/R9`，而 `RDI` 在 `REAL_REGS` 里、会被寄存器分配器真正占用。所以每次调用都 `push rdi/rsi/rdx/r8/r9` → 逆序压入实参 → `pop` 就位 → `syscall` → 先接住返回值 → 反序恢复。装载实参统一走 `R11`，不撞第四实参 `R10`。

顺带给 `alloc` 的 Linux 路径补了同一层保护：它之前直接发 `mmap`，会顺手打掉 `RDI/RSI/RDX/R8/R9`。这个隐患一直在，只是 S2 用例里 `alloc` 恰好都排在别的变量之前。

**（2）argc/argv 怎么进来。** 进程启动时 `rsp` 指向 `argc`，紧跟着是 `argv[]`。`_start` 里 `push rbp` 之后：`[rbp+8]=argc`、`[rbp+16]=&argv[0]`。把它们抄进数据段的两个槽 `__os_args`（16 字节），`os_argc/os_argv` 从槽里读。**不动函数调用约定、不占任何寄存器、不需要新的 ABI。**

**（3）共享与私有不合并。** `os_mmap_file`（MAP_PRIVATE=2）与 `os_mmap_shared`（MAP_SHARED=1）是两个内建，不是一个带开关的内建。开关参数会让人写出"我以为是私有，其实在改文件"的代码——这种错不可接受。

---

## 4. 踩到的两个坑（都是"看起来没事"的那类）

**坑一：`__rt_ovf_trap` 没有落点。** `s4_rw` 首建报"未定义符号 `__rt_ovf_trap`"。S3 里这个 trap 在裸机档直接 `return`（理由：没有消息可打印），但算术指令仍无条件 `jcc("jo", ...)`——**检查还在，落点没了**。S3 的两个用例一个不做算术、一个只 `exit(42)`，所以一直没暴露。补上落点后又冒出 `__bim_ovf_add`：溢出检查前的 `lea rcx, <文案>` 引的是不发射的 `BUILTIN_RDATA`，纯死代码。现在裸机档 trap 入口只 `call __rt_abort`，`lea` 只在非裸机档发；`INT64_MAX+1` 仍 `rc=1`。

**坑二：`os_mmap_file` 实参顺序写反。** 第一版把 `len` 当 `aa[2]`、`fd` 当 `aa[3]`，内核收到 `fd=6`（不存在）→ 返回 `-EBADF` → 程序拿 `-9` 当地址 → **SIGSEGV（rc=-11），不是报错**。教训：系统调用返回的负数当地址用，一定是段错误。所以探针不猜，直接打印 `fd` 和 `m`，看到 `-9` 就锁定 `-EBADF`。

---

## 5. 体积

| 用例 | 字节 |
| --- | --- |
| `s3_free42` | 5,072 |
| `s3_say` | 5,248 |
| `s4_argv` | 5,472 |
| `s4_os` | 5,968 |
| `s4_rw` | 6,064 |
| `s4_share` | 6,528 |
| `s4_map` | 6,704 |

全部在 8 KB 以内，最大者余量 1.4 KB。

---

## 6. 常量表

`open` 的 flags 用 Linux 原值，不做包装层：`O_RDONLY/WRONLY/RDWR = 0/1/2`，`O_CREAT=0x40`、`O_TRUNC=0x200`、`O_APPEND=0x400`。
`lseek` 的 whence：`SET=0`、`CUR=1`、`END=2`。
`struct stat`（144 字节）只承诺两处：`st_mode` @ +24（4 字节）、`st_size` @ +48（8 字节）。其余字段布局**不承诺**——把内核的占位槽写成语言契约是自找麻烦。所以 `os_stat_size/os_stat_mode` 做成内建，布局知识归编译器（和 `elem` 同理）。

---

## 7. 还没做的（诚实清单）

- **`envp`**：`argv` 之后就是环境变量表，还没解析（要的话是 `os_envc/os_envp`）。
- **`-errno` → 文字**：目前只保证"负数即失败"，`-2` 不会翻成"文件不存在"。要做得等 `errname(n)`。
- **`msync`**：写回靠内核回写脏页，进程退出前不保证落盘（同一内核内可见，掉电不保证）。要强保证得有 `os_msync`。
- **`MAP_SHARED` + `PROT_WRITE` 之外的组合**：只读共享映射、可执行映射都没有。
- **`os_fstat`**：有 fd 还要重走路径，浪费。

---

## 8. 复跑

```bash
python3 tests/sys/run_elf_tests.py --keep

python3 Impor.py native build tests/sys/s4_share.impor --freestanding -o /tmp/sh.elf
chmod +x /tmp/sh.elf && cd /tmp && ./sh.elf && od -c s4_e.txt
```

---

## 9. 下一刀：S5 前半段，加载器

材料齐了：`os_argv` 拿路径、`os_stat` 拿大小、`os_mmap_file` 拿整段字节，剩下的是**读 ELF 头**：

1. 校验 `\x7fELF`、`EI_CLASS=2`、`e_machine=62`；
2. 遍历程序头表，对每个 `PT_LOAD`：`os_mmap` 一段匿名内存（按 `p_vaddr` 对齐）、`memcpy` 拷贝 `p_filesz` 字节；
3. 跳到 `e_entry`。

第 3 步在这台机器上会撞到一个真问题：**跨地址跳转需要 `call` 一个动态地址**，而现在的 `asm` 只有 `lea_rip`+`call_rip`（相对寻址）。得先加一条 `call r/m64` 或 `jmp r/m64` 的发射能力——这是 S5 的第一件具体活。