# -*- coding: utf-8 -*-
"""Impor 内核引导原语（x86-64，Multiboot v1，零外部工具链）。

这一段是**唯一**一处手写机器码，原因不是偷懒，是硬件规定：

    x86-64 上没有任何固件接口会"直接"把控制权交给 64 位代码。
    Multiboot/GRUB/QEMU 一律在 32 位保护模式、分页关闭、平坦段下跳进来。
    要进 long mode，必须自己：装 GDT → 铺页表 → 置 CR4.PAE → 置 EFER.LME
    → 置 CR0.PG → 远跳。Linux 自己也有这段（arch/x86/boot/compressed/head_64.S），
    没有任何内核绕过它。

所以本模块把它们压缩成"一次性的引导前缀"，之后的所有代码（包括页表内容、
中断处理、调度）都由 Impor 源码决定。前缀长度固定、地址固定，方便回填。

内存约定（与 kernel 源码共享，改一处必须改另一处）：
    PML4  0x60000   PDPT 0x61000   PD 0x62000      （页表，物理直写）
    栈顶  0x400000                                  （4 MB 处，向下生长）
    身份映射 0~1 GB（512 个 2 MB 大页）

    引导期只能给 2 MB 大页：这段前缀跑在"分页刚打开、还没有任何可用内存管理"
    的时刻，一个 4 KB 页表就要 512 条 PTE、32 个页表页才铺满 64 MB，
    写这段的机器码量会翻几倍。4 KB 粒度由内核代码自己按需替换（见 tests/kern）。
"""
import struct

MB_MAGIC = 0x1BADB002
# bit0 模块按页对齐，bit1 要求提供内存信息 —— 都是最保守的选项
MB_FLAGS = 0x3

PMT_BASE = 0x60000
PDPT_BASE = 0x61000
PD_BASE = 0x62000
KERN_BASE = 0x100000     # Multiboot 约定：内核装在 1 MB
MBI_SLOT = 0x67500       # 引导期把 EBX（Multiboot 信息块）存这里
STACK_TOP = 0x400000

PAGE_2M = 0x200000
PD_ENTRIES = 512

# 段表：链接器把自己算出来的三段边界写进映像第 0 页的这个偏移。
# 为什么非要链接器写：内核起来时拿不到自己的 ELF 头（Multiboot 只给模块表），
# 段边界只有链接那一刻才知道；把它刻进映像，是"内核认识自己"的最短路径。
# 选 0xF00 是因为：第 0 页一定被第一个 PT_LOAD 载入，而 .text 从 base+0x1000 起，
# 0xF00 落在页尾的填充里，既不会被代码踩到，也不会越出载入范围。
SEGTAB_OFF = 0xF00
SEGTAB_MAGIC = 0x5345475441423031   # "SEGTAB01"，内核用它确认"这张表是链接器写的"
SEGTAB_QWORDS = 7                   # magic + text[2] + rodata[2] + data[2]


def _u32(v):
    return struct.pack("<I", v & 0xFFFFFFFF)


def _u64(v):
    return struct.pack("<Q", v & 0xFFFFFFFFFFFFFFFF)


def multiboot_header():
    """12 字节 multiboot v1 头（必须落在文件前 8192 字节内、4 字节对齐）。"""
    checksum = (-(MB_MAGIC + MB_FLAGS)) & 0xFFFFFFFF
    return _u32(MB_MAGIC) + _u32(MB_FLAGS) + _u32(checksum)


def gdt_bytes(text_vaddr):
    """3 项 GDT + 6 字节 GDTR 指针。总长 30，紧跟在 multiboot 头之后（偏移 12）。"""
    gdt = (
        _u64(0) +
        # 代码段：G=1 D=0 L=1 P=1 DPL=0 S=1 type=0xA → 0x00AF9A000000FFFF
        _u64(0x00AF9A000000FFFF) +
        # 数据段：G=1 D=1 L=0 P=1 DPL=0 S=1 type=0x2 → 0x00CF92000000FFFF
        _u64(0x00CF92000000FFFF)
    )
    # GDTR：limit = 24-1，base = text_vaddr + 12（GDT 就在 text 偏移 12 处）
    return gdt + struct.pack("<HI", 23, text_vaddr + 12)


def entry32_bytes(text_vaddr):
    """32 位入口代码。返回 (bytes, k64_disp_off)：后者是 EA 后 4 字节立即数的偏移。

    text_vaddr 必须与链接时的映像基址一致（= base + 0x1000，文本段固定从第二页起）。
    """
    b = bytearray()
    b += b"\xFA"                                   # cli
    # Multiboot 在 EBX 里给了信息块指针，固件只保证"进来到此刻"有效。
    # 先把 8 字节清零再存低 32 位，后面内核里直接 peek64 就是干净的指针。
    b += b"\xC7\x05" + _u32(MBI_SLOT) + _u32(0)    # mov dword [MBI_SLOT], 0
    b += b"\xC7\x05" + _u32(MBI_SLOT + 4) + _u32(0)
    b += b"\x89\x1D" + _u32(MBI_SLOT)              # mov [MBI_SLOT], ebx
    # lgdt 的操作数是"6 字节伪描述符"的地址，不是 GDT 本身的地址。
    # 伪描述符在偏移 36（12 头 + 24 GDT）处；它的 base 字段才指向偏移 12 的 GDT。
    b += b"\x0F\x01\x15" + _u32(text_vaddr + 36)   # lgdt [text+36]
    # PML4[0] → PDPT，PDPT[0] → PD
    b += b"\xC7\x05" + _u32(PMT_BASE) + _u32(PDPT_BASE | 3)
    b += b"\xC7\x05" + _u32(PMT_BASE + 4) + _u32(0)
    b += b"\xC7\x05" + _u32(PDPT_BASE) + _u32(PD_BASE | 3)
    b += b"\xC7\x05" + _u32(PDPT_BASE + 4) + _u32(0)
    # PD：512 项 × 2 MB，身份映射 0..1 GB，flags=0x83（P|RW|PS）
    loop_start = len(b)
    b += b"\xBF" + _u32(PD_BASE)                   # mov edi, PD_BASE
    b += b"\xB8" + _u32(0x83)                      # mov eax, 0x83
    b += b"\x31\xC9"                               # xor ecx, ecx
    body = len(b)
    b += b"\x89\x07"                               # mov [edi], eax
    b += b"\xC7\x47\x04" + _u32(0)                 # mov dword [edi+4], 0
    b += b"\x05" + _u32(PAGE_2M)                   # add eax, 0x200000
    b += b"\x83\xC7\x08"                           # add edi, 8
    b += b"\x41"                                   # inc ecx
    b += b"\x81\xF9" + _u32(PD_ENTRIES)            # cmp ecx, 512
    jne_at = len(b)
    b += b"\x75\x00"                               # jne body（下面回填 rel8）
    b[jne_at + 1] = (body - (jne_at + 2)) & 0xFF
    # CR4：PAE + OSFXSR + OSXMMEXCPT（我们的浮点用 SSE，内核里也得让 XMM 可用）
    b += b"\x0F\x20\xE0"                           # mov eax, cr4
    b += b"\x0D" + _u32(0x20 | 0x200 | 0x400)      # or eax, 0x620
    b += b"\x0F\x22\xE0"                           # mov cr4, eax
    # CR3 = PML4
    b += b"\xB8" + _u32(PMT_BASE)                  # mov eax, PMT_BASE
    b += b"\x0F\x22\xD8"                           # mov cr3, eax
    # EFER.LME | EFER.NXE
    # NXE（bit11）必须在**任何** PTE 的 NX 位置 1 之前打开：NXE=0 时 NX 是保留位，
    # 一旦带着它访问就是 #PF（err 里 P=1、但地址明明映射过，最难查的那种）。
    # 挂在引导前缀里打开，后面内核代码想用"数据页不可执行"就直接写 NX，不必再管 MSR。
    b += b"\xB9" + _u32(0xC0000080)                # mov ecx, 0xC0000080
    b += b"\x0F\x32"                               # rdmsr
    b += b"\x0D" + _u32(0x100 | 0x800)             # or eax, LME|NXE
    b += b"\x0F\x30"                               # wrmsr
    # CR0.PG | CR0.PE
    b += b"\x0F\x20\xC0"                           # mov eax, cr0
    b += b"\x0D" + _u32(0x80000001)                # or eax, 0x80000001
    b += b"\x0F\x22\xC0"                           # mov cr0, eax
    # 远跳：EA <目标 32 位绝对地址> 08 00
    b += b"\xEA"
    k64_disp_off = len(b)
    b += _u32(0)                                   # 回填 _kstart64 绝对地址
    b += b"\x08\x00"                               # 选择子 0x08（64 位代码段）
    return bytes(b), k64_disp_off


def kstart64_bytes():
    """64 位入口的"落地动作"：修段寄存器、换栈。之后由调用方 call main。"""
    b = bytearray()
    b += b"\x66\xB8\x10\x00"                       # mov ax, 0x10
    b += b"\x8E\xD8"                               # mov ds, ax
    b += b"\x8E\xC0"                               # mov es, ax
    b += b"\x8E\xD0"                               # mov ss, ax
    b += b"\x8E\xE0"                               # mov fs, ax
    b += b"\x8E\xE8"                               # mov gs, ax
    b += b"\x48\xBC" + _u64(STACK_TOP)             # movabs rsp, STACK_TOP
    return bytes(b)


def halt_bytes():
    """hlt 死循环：内核 main 返回后停在这，不再往下跑。"""
    return b"\xF4\xEB\xFD"

# ---------------------------------------------------------------------------
# 并发：上下文切换
# ---------------------------------------------------------------------------
# 这几条指令是"任务存在"的最小充分条件：保存被调用者保存寄存器 + 换栈 + ret。
# x86-64 的 ABI 规定 rbx/rbp/r12-r15 由被调用方保存，所以只要它们在栈上，
# 换掉 rsp 再 ret，就等于换了一条执行流——这正是 Linux 的 __switch_to 在干的事
# （它多做了 FPU/FS/CR3 之类）。不写这段就换不动栈，语言层没有能表达"改 rsp"的语法。

TASK_TRAMP_OFF = 0x100       # 任务蹦床在文本段内的固定偏移（base + 0x1000 + 0x100）


def ctx_switch_bytes():
    """save_slot 在 r10、新栈指针在 r11（调用方保证）。

    压 6 个被调用者保存寄存器 → 把当前 rsp 存进 [r10] → rsp 换成 r11 →
    弹回 6 个寄存器 → ret。ret 的目标就是另一个任务"上次停下的地方"。
    """
    return bytes((
        0x53,                    # push rbx
        0x55,                    # push rbp
        0x41, 0x54,              # push r12
        0x41, 0x55,              # push r13
        0x41, 0x56,              # push r14
        0x41, 0x57,              # push r15
        0x49, 0x89, 0x22,        # mov [r10], rsp
        0x4C, 0x89, 0xDC,        # mov rsp, r11
        0x41, 0x5F,              # pop r15
        0x41, 0x5E,              # pop r14
        0x41, 0x5D,              # pop r13
        0x41, 0x5C,              # pop r12
        0x5D,                    # pop rbp
        0x5B,                    # pop rbx
        0xC3,                    # ret
    ))


def task_frame(rbx_value):
    """给新任务铺一个假的"刚被 ctx_switch 切走"的栈帧。

    返回 6 个寄存器槽 + 返回地址，共 7 个 8 字节槽 = 56 字节。
    rbx 里放任务编号：蹦床会把它搬到 rdi 当第一个实参（SysV 调用约定）。
    """
    return (_u64(0) * 5) + _u64(rbx_value) + _u64(0)   # 占位，返回地址由调用方回填


# 内核会发入口桩的向量：8 #DF / 13 #GP / 14 #PF / 32 时钟（PIC 重映射后的 IRQ0）
ISR_VECTORS = (8, 13, 14, 32, 128)

# CPU 自己会压错误码的向量（Intel SDM Vol.3 表 6-1）。其余向量必须由桩补一个 0，
# 否则 k_irq 看到的「错误码 → rip」偏移会随向量漂移，这是最容易踩的一刀。
ERR_CODE_VECTORS = frozenset({8, 10, 11, 12, 13, 14, 17, 21, 29, 30})

# 桩 → k_irq 的交接槽：Impor 自己的函数调用没有寄存器契约（实参走哪只寄存器由
# 代码生成决定），所以不用 rdi/rsi 传，改成写固定内存地址。
IRQ_FRAME = 0x67000
# 桩压出来的帧布局（单位字节，从"帧指针"即 rsp 处往上数）：
#   0..119   15 个通用寄存器：r15 r14 r13 r12 rbp rbx r11 r10 r9 r8 rdi rsi rdx rcx rax
#   120      错误码（有/无由桩统一）
#   128      rip   136 cs   144 rflags   152 rsp   160 ss
# 换成另一条流时，手工铺的假帧必须照这个布局铺——少一层就是"回来时局部量全错"。
# 帧内各寄存器的位置（syscall 靠它们传参/回值：rax 号、rdi/rsi/rdx 参数）
FRAME_R15_OFF = 0
FRAME_RBX_OFF = 40
FRAME_R11_OFF = 48
FRAME_RDI_OFF = 80
FRAME_RSI_OFF = 88
FRAME_RDX_OFF = 96
FRAME_RCX_OFF = 104
FRAME_RAX_OFF = 112
FRAME_ERR_OFF = 120
FRAME_RIP_OFF = 128
FRAME_CS_OFF = 136
FRAME_RFLAGS_OFF = 144
FRAME_RSP_OFF = 152
FRAME_SS_OFF = 160
FRAME_BYTES = 168
IRQ_VEC = 0x67008
# 桩要知道「现在跑的是哪条流」，才能决定 fxsave 往哪块存。Impor 侧每次切换都更新它。
CUR_SLOT = 0x67010
# ring3 用的 GDT / TSS。内核自带的 GDT 只有 3 项（空 + 代码 + 数据），
# 降权需要用户段和 TSS（ring3 → ring0 换栈靠 TSS.rsp0，硬件只认这一个来源）。
GDT_BASE = 0x68000
GDTR_BASE = 0x68500
TSS_BASE = 0x69000
TSS_LIMIT = 103

SEL_KCODE = 0x08
SEL_KDATA = 0x10
SEL_UCODE = 0x18 | 3        # RPL=3：选择子的低两位就是"要去的特权级"
SEL_UDATA = 0x20 | 3
SEL_TSS = 0x28

# 5.30.0（S7）：快速系统调用。int 0x80 要查 IDT、过门、压 5 字帧；
# SYSCALL 是 MSR 直取——段和入口都从寄存器里读，不查表、不压帧。
# 代价全落在内核身上：硬件不换栈（进来还在用户 RSP 上）、不压帧，得自己来。
MSR_EFER = 0xC0000080
MSR_STAR = 0xC0000081
MSR_LSTAR = 0xC0000082
MSR_FMASK = 0xC0000084
EFER_SCE = 0x1              # EFER bit0：System Call Extensions，不开就是 #UD

# STAR 的两半：低半 [47:32] 是 SYSCALL 进来时装的 CS（SS 自动是 +8），
# 高半 [63:48] 是 SYSRET 回去时的基准（CS=+16，SS=+8）。
# 本内核的 GDT 是 kcode 08 / kdata 10 / ucode 18 / udata 20 / TSS 28——
# ucode 在前、udata 在后，和 SYSRET 要求的「udata 紧挨在 ucode 前 8 字节」正好相反。
# 所以高半留 0，返回路径走 iretq；真要 SYSRET 就得把 GDT 重排成 udata@18 / ucode@20，
# 那会把 k6/k7/k8 里的 cs=0x1B 断言全部改成 0x23。
STAR_VALUE = 0x08 << 32
# FMASK：进门时硬件按位「清」这些标志。IF 不清就是开着中断跑内核前半段，
# 一个时钟中断进来能把还没换完的栈踩穿；DF 不清则后面的串操作反向跑。
FMASK_VALUE = 0x400 | 0x100 | 0x4000 | 0x40000 | 0x200
# 入口桩 ↔ Impor 侧的三个交接槽（挨着 CUR_SLOT 放）
SYSCALL_URSP = 0x67018      # 进门第一件事：把用户栈指针存这里（不存就丢了）
SYSCALL_KSP = 0x67020       # 从这里取内核栈顶，进门后立刻换过去
SYSCALL_VEC = 129           # k_irq 看到的「向量号」：128=int 0x80，129=syscall

# 两条流各一块 512 字节 FXSAVE 区（16 字节对齐，fxsave 的硬要求）
FX_BASE = 0x540000      # 流 1：0x540000，流 2：0x540200
