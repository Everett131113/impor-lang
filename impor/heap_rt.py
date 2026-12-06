# -*- coding: utf-8 -*-
"""Impor 原生后端堆运行时：容器与自动 GC（脱离 CPython 的真实内存管理）。

机器码层（Win64 ABI）提供：
  · 堆段：VirtualAlloc 自管的连续堆区，块带 16 字节 header（size/tag/mark）；
  · 分配：gc_alloc 先查空闲链表，再 bump，空间不足触发 mark-sweep；
  · 回收：保守式根扫描（栈 + 全局）+ 按类型递归标记，清除不可达块并合并；
  · 容器：list（间接元素数组，支持 get/set/append/len/扩容）、动态 str。

统一栈帧：每个例程入口 push rbp/rbx/rsi/rdi（4 个非易失，32 字节），再
sub rsp,72（含 32 字节 shadow space + 40 字节局部），故例程内部可自由使用
rbx/rsi/rdi；局部槽 L1..L5 = [rbp-32..-64]。
"""
from .x64asm import REG

# GPR
RAX, RCX, RDX, RBX, RSP, RBP, RSI, RDI = (
    REG["rax"], REG["rcx"], REG["rdx"], REG["rbx"], REG["rsp"],
    REG["rbp"], REG["rsi"], REG["rdi"])
R8, R9, R10, R11 = REG["r8"], REG["r9"], REG["r10"], REG["r11"]
R12, R13, R14, R15 = REG["r12"], REG["r13"], REG["r14"], REG["r15"]

# 局部槽（相对 rbp）
L1, L2, L3, L4, L5 = -32, -40, -48, -56, -64
L6, L7, L8, L9 = -72, -80, -88, -96
SUB_LOC = 136

# ---- 全局结构（.data，符号 __gc_globals）布局 ----
# 5.10.0 段数组扩到 512 槽（最大段堆 32 MiB），为保守 GC 的浮垃圾预留峰值空间。
G_SYM = "__gc_globals"
MOD_G_SYM = "__mod_globals"
G_SEGS = 0                 # segs[GC_MAX_SEGS] 段基址数组（512×8=4096）
G_SEG_COUNT = 4096
G_FREE = 4104
G_CUR = 4112
G_BUMP = 4120
G_END = 4128
G_MARK = 4136
G_MTOP = 4144
G_MCAP = 4152
G_STACKBASE = 4160
G_BYTES = 4168
G_LINE = 4176              # 当前源码行号（调试信息，abort 时读取）
G_SIZE = 4192

# ---- 5.10.0 大对象空间（LOS）：超过单段的 VirtualAlloc 块也纳入 GC ----
# 槽位扩到 4096，避免拼接大串时被保守栈钉住的浮垃圾短暂占满 1024 槽而误报 OOM。
G_LOS_SLOTS = 4096         # 最多同时跟踪 4096 个大对象
G_LOS = G_SIZE             # 大对象块指针数组（4096×8 = 32768）
G_LOS_COUNT = G_LOS + G_LOS_SLOTS * 8   # 当前存活槽数（数组前部紧凑存放）
G_TOTAL = G_LOS_COUNT + 8  # 全局区总大小

GC_MAX_SEGS = 512
GC_SEG_SIZE = 1 << 20      # 1 MiB（原 64 KiB：段数为历史峰值，碎块易触顶 512）
# mark 栈须容纳最坏情况下同时待标记的对象：最大段堆 32 MiB / 最小块 32 B
# 约 100 万个对象，取 4 MiB 余量。栈满时绝不能静默丢弃（否则存活对象被误回收）。
MARK_STACK_BYTES = 1 << 22

HDR = 16
FREE_BIT = 1
MARK_BIT = 1 << 63
# 诊断门控：仅 gc_count <= GC_KEEP_AFTER 的 GC 真正回收，之后的当存活。
# 阶段3 中 gc_count > GC_KEEP_AFTER 即走存活路径。
#   =0：全部不回收；=1：仅第1次回收；=99：全部回收（当前会崩）。
GC_KEEP_AFTER = 999999
TAG_MASK = 0xFF

TAG_RAW = 0
TAG_LIST = 1
TAG_STR = 2
TAG_DICT = 3

LIST_LEN = 0
LIST_CAP = 8
LIST_ELEMS = 16
LIST_BYTES = 24

# 迭代器（for-in）：list 指针 + 当前索引
ITER_LIST = 0
ITER_IDX = 8
ITER_BYTES = 16

# 字典（tag=TAG_DICT）用户区字段（块绝对偏移 = 16 + 下列值）
DICT_COUNT = 0
DICT_CAP = 8
DICT_SLOTS = 16
DICT_BYTES = 24

# 槽（slots 为 RAW 数组，每槽 3 个 qword）
SLOT_KEY = 0
SLOT_VAL = 8
SLOT_STATE = 16
SLOT_BYTES = 24
STATE_EMPTY = 0
STATE_USED = 1
STATE_TOMB = 2
DICT_MIN_CAP = 8

MEM_COMMIT_RESERVE = 0x3000
PAGE_READWRITE = 0x4
MEM_RELEASE = 0x8000

M_INDEX = "__heap_index"
M_OOM = "__heap_oom"
M_STEP = "__heap_step"
M_KEY = "__heap_key"
M_MARKFULL = "__heap_markfull"
HEAP_RDATA = {
    M_INDEX: "列表索引越界\n".encode("utf-8") + b"\0",
    M_OOM: "内存不足（堆段已达上限）\n".encode("utf-8") + b"\0",
    M_STEP: "range 的步长不能为零\n".encode("utf-8") + b"\0",
    M_KEY: "字典键不存在\n".encode("utf-8") + b"\0",
    M_MARKFULL: "标记栈溢出（请增大 MARK_STACK_BYTES）\n".encode("utf-8") + b"\0",
}


class HeapRt:
    def __init__(self, asm, target="win", n_mod_globals=0):
        self.a = asm
        self.target = target
        self.n_mod_globals = n_mod_globals

    def _emit_mem_alloc(self, size_reg, prot_imm):
        """平台内存分配：size 在 size_reg，返回地址于 RAX。"""
        a = self.a
        if self.target == "linux":
            from . import linux_rt
            linux_rt.emit_anon_mmap(a, size_reg, prot_imm)
        else:
            a.xor_rr(RCX, RCX)
            a.mov_rr(RDX, size_reg)
            a.mov_imm32(R8, MEM_COMMIT_RESERVE)
            a.mov_imm32(R9, PAGE_READWRITE)
            a.call_rip("VirtualAlloc")

    def _gbase(self):
        self.a.lea_rip(R10, G_SYM)

    def _prologue(self):
        a = self.a
        a.push(RBP)
        a.mov_rr(RBP, RSP)            # rbp 指向当前帧，局部槽 [rbp-..] 才有效
        for r in (RBX, RSI, RDI):
            a.push(r)
        a.sub_rsp(SUB_LOC)

    def _epilogue(self):
        self.a.add_rsp(SUB_LOC)
        for r in (RDI, RSI, RBX, RBP):
            self.a.pop(r)
        self.a.ret()

    def _slot_zero(self, skip_lab):
        """RAX=data 已就绪。字符串：把数据区末尾的码点缓存槽清零。"""
        a = self.a
        a.load(R11, RBP, L2)                    # tag
        a.alu_ri("cmp", R11, TAG_STR)
        a.jcc("jne", skip_lab)
        a.mov_rr(R11, RAX)
        a.load(R10, RBP, L1)                    # 原始用户字节数
        a.alu_rr("add", R11, R10)               # data + n（null 终止符）
        a.alu_ri("add", R11, 1)                 # 槽地址 = data + n + 1
        a.xor_rr(R10, R10)
        a.store(R10, R11, 0)                    # 8 字节清零
        a.label(skip_lab)

    def emit(self):
        self._heap_init()
        self._new_seg()
        self._gc_alloc()
        self._find_block()
        self._eq_dyn()
        self._mark_push()
        self._gc()
        self._list_new()
        self._list_get()
        self._list_set()
        self._list_store()
        self._list_append()
        self._list_len()
        self._range()
        self._iter_new()
        self._str_new()
        self._dict_new()
        self._hash()
        self._dict_find_slot()
        self._dict_get()
        self._dict_contains()
        self._dict_store()
        self._dict_grow()
        self._dict_len()

    # ============================================================
    # 堆初始化：RCX = 启动栈底
    # ============================================================
    def _heap_init(self):
        a = self.a
        a.label("__rt_heap_init")
        self._prologue()
        a.store(RCX, RBP, L1)                   # 栈底
        a.mov_imm32(R11, MARK_STACK_BYTES)
        self._emit_mem_alloc(R11, 3)            # PROT_READ|PROT_WRITE
        self._gbase()
        a.store(RAX, R10, G_MARK)
        a.store(RAX, R10, G_MTOP)
        a.mov_imm32(R11, MARK_STACK_BYTES)
        a.store(R11, R10, G_MCAP)
        a.load(R11, RBP, L1)
        a.store(R11, R10, G_STACKBASE)
        a.call("__rt_new_seg")
        self._epilogue()

    # ============================================================
    # 新堆段
    # ============================================================
    def _new_seg(self):
        a = self.a
        a.label("__rt_new_seg")
        self._prologue()
        a.mov_imm32(R11, GC_SEG_SIZE)
        self._emit_mem_alloc(R11, 3)            # PROT_READ|PROT_WRITE
        if self.target == "linux":
            # mmap 失败返回 -errno（落在最高页），有效用户地址为正
            a.mov_imm64(R11, 0xFFFFFFFFFFFFF000)
            a.alu_rr("cmp", RAX, R11)
            a.jcc("jae", "__ns_abort")
        else:
            a.test_rr(RAX, RAX)
            a.jcc("je", "__ns_abort")
        a.store(RAX, RBP, L1)                   # seg
        self._gbase()
        a.load(R11, R10, G_SEG_COUNT)
        a.alu_ri("cmp", R11, GC_MAX_SEGS)
        a.jcc("jge", "__ns_abort")
        a.mov_rr(R9, R11)
        a.shift_imm("shl", R9, 3)
        a.load(R8, RBP, L1)
        a.store_idx(R8, R10, R9, 1, G_SEGS)
        a.alu_ri("add", R11, 1)
        a.store(R11, R10, G_SEG_COUNT)
        a.store(R8, R10, G_CUR)
        a.store(R8, R10, G_BUMP)
        a.mov_rr(R9, R8)
        a.mov_imm32(R11, GC_SEG_SIZE)
        a.alu_rr("add", R9, R11)
        a.store(R9, R10, G_END)
        a.load(RAX, RBP, L1)
        self._epilogue()
        a.label("__ns_abort")
        a.lea_rip(RCX, M_OOM)
        a.call("__rt_abort")

    # ============================================================
    # 分配：RCX=data_bytes RDX=tag -> RAX=数据区
    # ============================================================
    def _gc_alloc(self):
        a = self.a
        a.label("__rt_gc_alloc")
        self._prologue()
        a.store(RCX, RBP, L1)
        a.store(RDX, RBP, L2)
        # 5.10.0 字符串码点缓存槽：数据区末尾多留 8 字节，存放码点偏移表指针。
        # L1 仍保存原始用户字节数（未加 8），用于定位该槽。
        a.alu_ri("cmp", RDX, TAG_STR)
        a.jcc("jne", "__ga_noslot")
        a.alu_ri("add", RCX, 9)
        a.label("__ga_noslot")
        a.mov_rr(R11, RCX)
        a.alu_ri("add", R11, 15)
        a.alu_ri("and", R11, ~15)
        a.alu_ri("add", R11, HDR)
        a.store(R11, RBP, L3)                   # need
        # 最小块钳制：保证数据区地址 block+16 落在 [block, block+size) 内。
        # 否则 size=16 的零数据区块，其 block+16 会被 find_block 误归到下一块，
        # 导致该块在 GC 时漏标被错误回收（悬空指针）。
        a.alu_ri("cmp", R11, 32)
        a.jcc("jge", "__ga_min_ok")
        a.mov_imm32(R11, 32)
        a.store(R11, RBP, L3)
        a.label("__ga_min_ok")
        # 5.10.0 大对象：need 超过一个 GC 段时，bump 无法容纳，改走 VirtualAlloc
        # 永久块路径（不进 G_SEGS/空闲链，GC 不回收）。
        a.mov_imm32(R9, GC_SEG_SIZE)
        a.alu_rr("cmp", R11, R9)
        a.jcc("ja", "__lo_path")
        a.xor_rr(R11, R11)
        a.store(R11, RBP, L5)                   # gc_done 标志：本轮是否已做过 GC

        # ---------- 空闲链表首次适配 ----------
        a.label("__ff_restart")
        self._gbase()
        a.load(R11, R10, G_FREE)
        a.mov_rr(RDI, R11)                      # cur = head
        a.xor_rr(RSI, RSI)                      # prev = 0
        a.label("__ff_l")
        a.test_rr(RDI, RDI)
        a.jcc("je", "__ff_none")                # 链表耗尽，走 bump
        a.load(R11, RDI, 0)
        a.alu_ri("and", R11, ~FREE_BIT)
        a.mov_rr(RBX, R11)                      # rbx = fsize
        a.load(R11, RBP, L3)
        a.alu_rr("cmp", RBX, R11)
        a.jcc("jb", "__ff_adv")                 # fsize < need
        # 命中：remainder = fsize - need
        a.mov_rr(R11, RBX)
        a.load(R9, RBP, L3)
        a.alu_rr("sub", R11, R9)
        a.alu_ri("cmp", R11, 32)
        a.jcc("jb", "__ff_whole")
        # 分裂：new = cur + need
        a.mov_rr(R8, RDI)
        a.load(R9, RBP, L3)
        a.alu_rr("add", R8, R9)                 # R8 = new free block
        a.mov_rr(R9, RBX)
        a.load(R11, RBP, L3)
        a.alu_rr("sub", R9, R11)                # R9 = remainder
        a.mov_rr(R11, R9)
        a.alu_ri("or", R11, FREE_BIT)
        a.store(R11, R8, 0)                     # [new] = remainder|FREE
        a.load(R11, RDI, 8)
        a.store(R11, R8, 8)                     # new.next = cur.next
        a.test_rr(RSI, RSI)
        a.jcc("jne", "__ff_via_prev")
        self._gbase()
        a.store(R8, R10, G_FREE)
        a.jmp("__ff_split_done")
        a.label("__ff_via_prev")
        a.store(R8, RSI, 8)
        a.label("__ff_split_done")
        a.load(R11, RBP, L3)
        a.store(R11, RDI, 0)                     # cur size = need（清 FREE）
        a.jmp("__ff_init")
        a.label("__ff_whole")
        a.load(R11, RDI, 8)                      # cur.next
        a.test_rr(RSI, RSI)
        a.jcc("jne", "__ff_whole_prev")
        self._gbase()
        a.store(R11, R10, G_FREE)
        a.jmp("__ff_init")
        a.label("__ff_whole_prev")
        a.store(R11, RSI, 8)
        a.label("__ff_init")
        # 诊断：记录从空闲链复用的块（32字节/条：block, tag, need, gc_count）
        a.lea_rip(R8, "__reuse_n")
        a.load(R9, R8, 0)
        a.alu_ri("cmp", R9, 512)
        a.jcc("jae", "__reuse_skip")
        a.lea_rip(R10, "__reuse")
        a.store_idx(RDI, R10, R9, 8, 0)
        a.load(R11, RBP, L2)
        a.store_idx(R11, R10, R9, 8, 8)
        a.load(R11, RBP, L3)
        a.store_idx(R11, R10, R9, 8, 16)
        a.lea_rip(R11, "__gc_count")
        a.load(R11, R11, 0)
        a.store_idx(R11, R10, R9, 8, 24)
        a.alu_ri("add", R9, 1)
        a.store(R9, R8, 0)
        a.label("__reuse_skip")
        a.load(R11, RBP, L2)
        a.store(R11, RDI, 8)                     # 写 tag
        self._gbase()
        a.load(R11, R10, G_BYTES)
        a.load(R9, RBP, L3)
        a.alu_rr("add", R11, R9)
        a.store(R11, R10, G_BYTES)
        a.mov_rr(RAX, RDI)
        a.alu_ri("add", RAX, HDR)
        self._slot_zero("__ga_sz1")
        self._epilogue()
        a.label("__ff_adv")
        a.mov_rr(RSI, RDI)
        a.load(R11, RDI, 8)
        a.mov_rr(RDI, R11)
        a.jmp("__ff_l")
        a.label("__ff_none")

        # ---------- bump 分配（原逻辑） ----------
        self._gbase()
        a.load(RAX, R10, G_BUMP)
        a.load(R9, R10, G_END)
        a.mov_rr(R8, RAX)
        a.load(R11, RBP, L3)
        a.alu_rr("add", R8, R11)
        a.alu_rr("cmp", R8, R9)
        a.jcc("jbe", "__ga_have")
        # 当前段 bump 不足。先看本轮是否已 GC 过：
        #   未 GC -> 做一次 mark-sweep，然后跳回空闲链入口，复用回收块；
        #   已 GC -> 空闲链与 bump 都无法满足，才开新段。
        a.load(R11, RBP, L5)
        a.test_rr(R11, R11)
        a.jcc("jne", "__ga_do_seg")
        a.mov_imm32(R11, 1)
        a.store(R11, RBP, L5)
        a.call("__rt_gc")
        a.jmp("__ff_restart")
        a.label("__ga_do_seg")
        a.call("__rt_new_seg")
        self._gbase()
        a.load(RAX, R10, G_BUMP)
        a.label("__ga_have")
        a.store(RAX, RBP, L4)                   # block
        a.load(R11, RBP, L3)
        a.alu_rr("add", R11, RAX)
        a.store(R11, R10, G_BUMP)
        a.load(RBX, RBP, L4)
        a.load(R11, RBP, L3)
        a.store(R11, RBX, 0)
        a.load(R11, RBP, L2)
        a.store(R11, RBX, 8)
        a.load(R11, RBP, L3)
        a.load(R9, R10, G_BYTES)
        a.alu_rr("add", R9, R11)
        a.store(R9, R10, G_BYTES)
        a.mov_rr(RAX, RBX)
        a.alu_ri("add", RAX, HDR)
        self._slot_zero("__ga_sz2")
        self._epilogue()

        # ---------- 5.10.0 大对象永久块 ----------
        # R11 仍为 need（含 HDR，16 对齐）。VirtualAlloc 精确大小，写 header
        # 后注册到大对象空间 G_LOS，使 GC 能像普通块一样标记/回收它；
        # 字符串为裸字节不含 GC 指针，无需标记其内部。
        a.label("__lo_path")
        a.mov_rr(RDX, R11)
        # 5.18.0：大对象块按目标平台分配（win=VirtualAlloc，linux=anon mmap）。
        # 旧的裸 call_rip("VirtualAlloc") 会让 ELF 产物多出一条 Windows 导入，
        # 导致 linux 目标在链接期就失败（实测：ELF 链接期未解析符号: VirtualAlloc）。
        self._emit_mem_alloc(RDX, 3)             # PROT_READ|PROT_WRITE
        a.test_rr(RAX, RAX)
        a.jcc("je", "__ns_abort")
        a.load(R11, RBP, L3)
        a.store(R11, RAX, 0)                     # [block].size = need
        a.load(R11, RBP, L2)
        a.store(R11, RAX, 8)                     # [block].tag = 用户 tag
        a.store(RAX, RBP, L6)                    # 暂存块指针
        # ---- 找空槽：count < slots 直接放；满则先 GC 再试 ----
        a.label("__lo_retry")
        self._gbase()
        a.load(R11, R10, G_LOS_COUNT)
        a.mov_imm32(R9, G_LOS_SLOTS)
        a.alu_rr("cmp", R11, R9)
        a.jcc("jb", "__lo_put")
        a.load(R11, RBP, L5)                     # L5 复用为"已 GC"标志
        a.test_rr(R11, R11)
        a.jcc("jne", "__ns_abort")               # 已 GC 仍满，无法跟踪
        a.mov_imm32(R11, 1)
        a.store(R11, RBP, L5)
        a.call("__rt_gc")
        a.jmp("__lo_retry")
        a.label("__lo_put")
        # R11 = count（元素索引），R10 = gbase；LOS[count] = block，scale=8
        a.load(RAX, RBP, L6)
        a.store_idx(RAX, R10, R11, 8, G_LOS)
        a.alu_ri("add", R11, 1)
        a.store(R11, R10, G_LOS_COUNT)
        a.alu_ri("add", RAX, HDR)
        self._slot_zero("__ga_sz3")
        self._epilogue()

    # ============================================================
    # 定位候选地址所属块：RCX=addr -> RAX=块 header 或 0
    # ============================================================
    def _find_block(self):
        a = self.a
        a.label("__rt_find_block")
        self._prologue()
        a.store(RCX, RBP, L1)                   # addr
        a.xor_rr(R11, R11)
        a.store(R11, RBP, L2)                   # 结果
        a.xor_rr(RBX, RBX)                      # seg idx
        a.label("__fb_seg_l")
        self._gbase()
        a.load(R11, R10, G_SEG_COUNT)
        a.alu_rr("cmp", RBX, R11)
        a.jcc("jge", "__fb_los")
        a.mov_rr(R8, RBX)
        a.shift_imm("shl", R8, 3)
        a.load_idx(RSI, R10, R8, 1, G_SEGS)     # seg
        a.load(R11, RBP, L1)
        a.alu_rr("cmp", R11, RSI)
        a.jcc("jb", "__fb_next")
        a.mov_rr(R9, RSI)
        a.mov_imm32(R11, GC_SEG_SIZE)
        a.alu_rr("add", R9, R11)
        a.load(R11, RBP, L1)
        a.alu_rr("cmp", R11, R9)
        a.jcc("jae", "__fb_next")              # 5.10.0 无符号上界，addr=-1 等哨兵安全跳过
        a.label("__fb_blk_l")
        a.load(R11, RSI, 0)
        a.alu_ri("and", R11, ~FREE_BIT)
        a.test_rr(R11, R11)
        a.jcc("je", "__fb_done")               # size=0 未分配块，无法前进
        a.mov_rr(R9, RSI)
        a.alu_rr("add", R9, R11)               # 块结束
        a.load(R8, RBP, L1)
        a.alu_rr("cmp", R8, R9)
        a.jcc("jb", "__fb_hit")
        a.mov_rr(RSI, R9)
        a.jmp("__fb_blk_l")
        a.label("__fb_hit")
        a.store(RSI, RBP, L2)
        a.jmp("__fb_done")
        a.label("__fb_next")
        a.alu_ri("add", RBX, 1)
        a.jmp("__fb_seg_l")

        # ---- 大对象空间：addr 落在某个 LOS 块 [b, b+size) 内即命中 ----
        a.label("__fb_los")
        a.xor_rr(RBX, RBX)                      # i = 0
        a.label("__fb_lo_l")
        self._gbase()
        a.load(R11, R10, G_LOS_COUNT)
        a.alu_rr("cmp", RBX, R11)
        a.jcc("jge", "__fb_done")
        a.mov_rr(R8, RBX)
        a.shift_imm("shl", R8, 3)
        a.load_idx(RSI, R10, R8, 1, G_LOS)      # block
        a.test_rr(RSI, RSI)
        a.jcc("je", "__fb_lo_next")
        a.load(R11, RBP, L1)                    # addr
        a.alu_rr("cmp", R11, RSI)
        a.jcc("jb", "__fb_lo_next")
        a.mov_rr(R9, RSI)
        a.load(R11, RSI, 0)                     # block.size
        a.alu_rr("add", R9, R11)                # block + size
        a.load(R11, RBP, L1)
        a.alu_rr("cmp", R11, R9)
        a.jcc("jae", "__fb_lo_next")           # 5.10.0 无符号上界，哨兵安全跳过
        a.store(RSI, RBP, L2)                   # 命中
        a.jmp("__fb_done")
        a.label("__fb_lo_next")
        a.alu_ri("add", RBX, 1)
        a.jmp("__fb_lo_l")
        a.label("__fb_done")
        a.load(RAX, RBP, L2)
        self._epilogue()

    # ============================================================
    # 动态相等：RCX=a, RDX=b -> RAX=0/1
    # 两侧静态类型均为 unknown 时使用：运行时判断 a 是否字符串，
    # 字符串走 __rt_str_eq 内容比较，否则按整数（含指针）比较。
    # 语言语义保证 str 只与 str 做 ==，故 a 为 str 时 b 必为 str。
    # ============================================================
    def _eq_dyn(self):
        a = self.a
        a.label("__rt_eq_dyn")
        self._prologue()
        a.store(RCX, RBP, L1)                  # a
        a.store(RDX, RBP, L2)                  # b
        a.call("__rt_find_block")              # block = find_block(a)
        a.test_rr(RAX, RAX)
        a.jcc("je", "__ed_int")                # 不在 GC 堆 -> 整数
        a.load(R11, RAX, 8)                    # block.tag
        a.alu_ri("and", R11, TAG_MASK)
        a.alu_ri("cmp", R11, TAG_STR)
        a.jcc("jne", "__ed_int")               # 非字符串块 -> 整数
        a.load(RCX, RBP, L1)                   # 字符串：str_eq(a,b)
        a.load(RDX, RBP, L2)
        a.call("__rt_str_eq")
        a.jmp("__ed_ret")
        a.label("__ed_int")
        a.load(R10, RBP, L1)
        a.load(R11, RBP, L2)
        a.xor_rr(RAX, RAX)
        a.alu_rr("cmp", R10, R11)
        a.setcc("je", RAX)
        a.label("__ed_ret")
        self._epilogue()

    # ============================================================
    # 标记入栈：RCX=块
    # ============================================================
    def _mark_push(self):
        a = self.a
        a.label("__rt_mark_push")
        self._prologue()
        a.test_rr(RCX, RCX)
        a.jcc("je", "__mp_ret")
        a.load(R11, RCX, 8)
        a.mov_imm64(R8, MARK_BIT)
        a.test_rr(R11, R8)
        a.jcc("jne", "__mp_ret")
        self._gbase()
        a.load(RDX, R10, G_MTOP)
        a.load(R9, R10, G_MARK)
        a.load(R8, R10, G_MCAP)
        a.mov_rr(R11, R9)
        a.alu_rr("add", R11, R8)
        a.alu_rr("cmp", RDX, R11)
        a.jcc("jge", "__mp_full")
        a.store(RCX, RDX, 0)
        a.alu_ri("add", RDX, 8)
        a.store(RDX, R10, G_MTOP)
        a.jmp("__mp_ret")
        a.label("__mp_full")
        a.lea_rip(RCX, M_MARKFULL)
        a.call("__rt_abort")
        a.label("__mp_ret")
        self._epilogue()

    # ============================================================
    # mark-sweep GC（见后续实现）
    # ============================================================
    def _gc(self):
        a = self.a
        a.label("__rt_gc")
        self._prologue()
        a.lea_rip(R11, "__gc_count")
        a.load(R8, R11, 0)
        a.alu_ri("add", R8, 1)
        a.store(R8, R11, 0)

        # ---------- 阶段 0：重置 mark 栈 ----------
        self._gbase()
        a.load(R11, R10, G_MARK)
        a.store(R11, R10, G_MTOP)

        # ---------- 阶段 0.5：callee-saved 寄存器根（r12-r15 从不被压栈） ----------
        # 这些寄存器在整个运行时调用链中保持用户值，GC 必须显式将其作为根。
        for k, rreg in enumerate((R12, R13, R14, R15)):
            a.mov_rr(RCX, rreg)
            a.call("__rt_find_block")
            a.test_rr(RAX, RAX)
            a.jcc("je", "__gc_reg_skip_%d" % k)
            a.mov_rr(RCX, RAX)
            a.call("__rt_mark_push")
            a.label("__gc_reg_skip_%d" % k)

        # ---------- 阶段 0.6：模块全局区 __mod_globals 每个槽作为根 ----------
        # 模块全局存于固定区，不在任何栈帧/寄存器里，必须显式扫描，否则
        # 全局引用的字符串/容器会被误回收，后续读到损坏数据（表现为死循环/崩溃）。
        if self.n_mod_globals > 0:
            a.lea_rip(R11, MOD_G_SYM)
            a.store(R11, RBP, L8)                    # cursor = 全局区基址
            a.mov_imm32(R11, self.n_mod_globals)
            a.store(R11, RBP, L7)                    # remaining = 槽数
            a.label("__gcm_l")
            a.load(R11, RBP, L7)
            a.test_rr(R11, R11)
            a.jcc("je", "__gcm_done")
            a.load(R11, RBP, L8)
            a.load(RCX, R11, 0)                      # 候选指针
            a.call("__rt_find_block")
            a.test_rr(RAX, RAX)
            a.jcc("je", "__gcm_skip")
            a.mov_rr(RCX, RAX)
            a.call("__rt_mark_push")
            a.label("__gcm_skip")
            a.load(R11, RBP, L8)
            a.alu_ri("add", R11, 8)
            a.store(R11, RBP, L8)
            a.load(R11, RBP, L7)
            a.alu_ri("sub", R11, 1)
            a.store(R11, RBP, L7)
            a.jmp("__gcm_l")
            a.label("__gcm_done")

        # ---------- 阶段 1：保守根扫描（当前栈顶到栈底，覆盖全部帧） ----------
        self._gbase()
        a.mov_rr(R11, RSP)                 # 从当前栈顶开始，不依赖精确帧链
        a.store(R11, RBP, L1)
        a.load(R11, R10, G_STACKBASE)
        a.store(R11, RBP, L2)              # 扫描终点
        a.load(RBX, RBP, L1)               # rbx = cursor
        a.label("__gc1_l")
        a.load(R11, RBP, L2)
        a.alu_rr("cmp", RBX, R11)
        a.jcc("jge", "__gc1_done")
        a.load(RCX, RBX, 0)                # 候选指针
        a.call("__rt_find_block")
        a.test_rr(RAX, RAX)
        a.jcc("je", "__gc1_fb0")
        a.mov_rr(RCX, RAX)
        a.call("__rt_mark_push")
        a.jmp("__gc1_next")
        a.label("__gc1_fb0")
        # 诊断：仅第2次 GC，候选非零却 find_block=0 -> 记录 [候选, 栈地址]
        a.load(R8, RBX, 0)
        a.test_rr(R8, R8)
        a.jcc("je", "__gc1_next")
        a.lea_rip(R9, "__gc_count")
        a.load(R9, R9, 0)
        a.mov_imm32(R11, 2)
        a.alu_rr("cmp", R9, R11)
        a.jcc("jne", "__gc1_next")
        a.lea_rip(R9, "__fbmiss_n")
        a.load(R11, R9, 0)
        a.alu_ri("cmp", R11, 512)
        a.jcc("jae", "__fbmiss_skip")
        a.lea_rip(RCX, "__fbmiss")
        a.load(R8, RBX, 0)
        a.store_idx(R8, RCX, R11, 8, 0)
        a.mov_rr(R8, RBX)
        a.store_idx(R8, RCX, R11, 8, 8)
        a.alu_ri("add", R11, 1)
        a.lea_rip(R9, "__fbmiss_n")
        a.store(R11, R9, 0)
        a.label("__fbmiss_skip")
        a.label("__gc1_next")
        a.alu_ri("add", RBX, 8)
        a.jmp("__gc1_l")
        a.label("__gc1_done")

        # ---------- 阶段 2：按 tag 递归标记 ----------
        a.label("__gc2_l")
        self._gbase()
        a.load(R11, R10, G_MTOP)
        a.load(R9, R10, G_MARK)
        a.alu_rr("cmp", R11, R9)
        a.jcc("jbe", "__gc2_done")
        a.alu_ri("sub", R11, 8)
        a.store(R11, R10, G_MTOP)
        a.load(RDI, R11, 0)                # rdi = 块 b
        a.load(R11, RDI, 8)
        a.mov_imm64(R8, MARK_BIT)
        a.alu_rr("or", R11, R8)
        a.store(R11, RDI, 8)               # 置 mark bit
        a.load(R11, RDI, 8)
        a.mov_imm32(R8, TAG_MASK)
        a.alu_rr("and", R11, R8)
        a.store(R11, RBP, L3)              # tag
        # 阶段2 处理 trace：每条16字节 [block, tag]，用 scale=8、index=2n
        a.lea_rip(R8, "__trace_n")
        a.load(R9, R8, 0)                   # n
        a.alu_ri("cmp", R9, 2048)
        a.jcc("jae", "__trace_skip")
        a.mov_rr(RAX, R9)
        a.alu_rr("add", RAX, RAX)            # 2n
        a.mov_rr(R9, RAX)
        a.lea_rip(RAX, "__trace")
        a.store_idx(RDI, RAX, R9, 8, 0)
        a.store_idx(R11, RAX, R9, 8, 8)
        a.lea_rip(R9, "__trace_n")
        a.load(RAX, R9, 0)
        a.alu_ri("add", RAX, 1)
        a.store(RAX, R9, 0)
        a.label("__trace_skip")
        a.alu_ri("cmp", R11, TAG_LIST)
        a.jcc("jne", "__gc2_check_dict")   # 非 list：再判断是否 dict
        # list：先保 elems 数组，再遍历元素
        a.load(RSI, RDI, 32)               # elems
        a.test_rr(RSI, RSI)
        a.jcc("je", "__gc2_next")
        a.mov_rr(RCX, RSI)
        a.call("__rt_find_block")
        a.test_rr(RAX, RAX)
        a.jcc("je", "__gc2_elems_miss")
        a.store(RAX, RBP, L6)                 # 暂存 fbresult
        # ltrace：每条24字节 [list, elems, fbresult]，index=3n，scale=8
        a.lea_rip(R8, "__ltrace_n")
        a.load(R11, R8, 0)                    # n
        a.alu_ri("cmp", R11, 341)
        a.jcc("jae", "__ltrace_skip")
        a.mov_rr(R9, R11)
        a.alu_rr("add", R9, R9)               # 2n
        a.alu_rr("add", R9, R11)              # 3n
        a.lea_rip(R11, "__ltrace")
        a.store_idx(RDI, R11, R9, 8, 0)
        a.store_idx(RSI, R11, R9, 8, 8)
        a.load(RAX, RBP, L6)
        a.store_idx(RAX, R11, R9, 8, 16)
        a.load(R11, R8, 0)
        a.alu_ri("add", R11, 1)
        a.store(R11, R8, 0)
        a.label("__ltrace_skip")
        a.load(RCX, RBP, L6)                  # RCX = fbresult
        a.call("__rt_mark_push")
        a.jmp("__gc2_elems_ok")
        a.label("__gc2_elems_miss")
        a.lea_rip(R8, "__miss_n")
        a.load(R9, R8, 0)
        a.alu_ri("cmp", R9, 512)
        a.jcc("jae", "__miss_skip")
        a.lea_rip(R11, "__miss_buf")
        a.store_idx(RSI, R11, R9, 8, 0)
        a.alu_ri("add", R9, 1)
        a.store(R9, R8, 0)
        a.label("__miss_skip")
        a.label("__gc2_elems_ok")
        a.load(RBX, RDI, 16)               # len
        a.xor_rr(R11, R11)
        a.store(R11, RBP, L4)              # i = 0
        a.label("__gc2_el_l")
        a.load(R11, RBP, L4)
        a.alu_rr("cmp", R11, RBX)
        a.jcc("jge", "__gc2_next")
        a.load(R9, RBP, L4)
        a.load_idx(RCX, RSI, R9, 8, 0)
        a.call("__rt_find_block")
        a.test_rr(RAX, RAX)
        a.jcc("je", "__gc2_el_n")
        a.mov_rr(RCX, RAX)
        a.call("__rt_mark_push")
        a.label("__gc2_el_n")
        a.load(R11, RBP, L4)
        a.alu_ri("add", R11, 1)
        a.store(R11, RBP, L4)
        a.jmp("__gc2_el_l")
        # ---- dict：标记 slots 块，再遍历每个占用槽的 key/val ----
        a.label("__gc2_check_dict")
        a.load(R11, RBP, L3)
        a.alu_ri("cmp", R11, TAG_DICT)
        a.jcc("jne", "__gc2_check_str")
        a.load(RSI, RDI, HDR + DICT_SLOTS)     # slots
        a.test_rr(RSI, RSI)
        a.jcc("je", "__gc2_next")
        a.mov_rr(RCX, RSI)
        a.call("__rt_find_block")
        a.test_rr(RAX, RAX)
        a.jcc("je", "__gc2_ds_ok")
        a.mov_rr(RCX, RAX)
        a.call("__rt_mark_push")
        a.label("__gc2_ds_ok")
        a.load(RBX, RDI, HDR + DICT_CAP)       # cap
        a.xor_rr(R11, R11)
        a.store(R11, RBP, L4)                  # i = 0
        a.label("__gc2_d_l")
        a.load(R11, RBP, L4)
        a.alu_rr("cmp", R11, RBX)
        a.jcc("jge", "__gc2_next")
        a.load(R10, RBP, L4)                   # 槽基址 = slots + i*24
        a.mov_imm32(R9, SLOT_BYTES)
        a.imul_rr(R10, R9)
        a.alu_rr("add", R10, RSI)
        a.store(R10, RBP, L9)                  # 保存槽基址：find_block/mark_push
        # 内部经 _gbase() 改写 R10，后续必须从 L9 恢复
        a.load(R9, R10, SLOT_STATE)
        a.alu_ri("cmp", R9, STATE_USED)
        a.jcc("jne", "__gc2_d_n")
        a.load(RCX, R10, SLOT_KEY)             # key
        a.call("__rt_find_block")
        a.test_rr(RAX, RAX)
        a.jcc("je", "__gc2_d_keyn")
        a.mov_rr(RCX, RAX)
        a.call("__rt_mark_push")
        a.label("__gc2_d_keyn")
        a.load(R10, RBP, L9)                   # 恢复槽基址
        a.load(RCX, R10, SLOT_VAL)             # val
        a.call("__rt_find_block")
        a.test_rr(RAX, RAX)
        a.jcc("je", "__gc2_d_n")
        a.mov_rr(RCX, RAX)
        a.call("__rt_mark_push")
        a.label("__gc2_d_n")
        a.load(R11, RBP, L4)
        a.alu_ri("add", R11, 1)
        a.store(R11, RBP, L4)
        a.jmp("__gc2_d_l")
        # ---- 字符串：扫描其缓存槽里的码点表指针，存活则标记 ----
        a.label("__gc2_check_str")
        a.load(R11, RBP, L3)
        a.alu_ri("cmp", R11, TAG_STR)
        a.jcc("jne", "__gc2_next")
        a.mov_rr(RCX, RDI)
        a.alu_ri("add", RCX, HDR)                 # 数据区 = block+HDR
        a.call("__rt_strlen")                     # RAX = byte_len
        a.mov_rr(R11, RDI)
        a.alu_ri("add", R11, HDR)
        a.alu_rr("add", R11, RAX)
        a.alu_ri("add", R11, 1)                   # 槽地址
        a.load(R8, R11, 0)                        # table
        a.test_rr(R8, R8)
        a.jcc("je", "__gc2_next")
        a.mov_rr(RCX, R8)
        a.call("__rt_find_block")
        a.test_rr(RAX, RAX)
        a.jcc("je", "__gc2_next")
        a.mov_rr(RCX, RAX)
        a.call("__rt_mark_push")
        a.jmp("__gc2_next")
        a.label("__gc2_next")
        a.jmp("__gc2_l")
        a.label("__gc2_done")
        # ===== 诊断：每块记录 16 字节 [块地址, 块+8原始(tag/mark)] =====
        a.lea_rip(R11, "__diag")
        a.store(R11, RBP, L9)
        a.mov_rr(R8, R11)
        a.alu_ri("add", R8, 65536)
        a.store(R8, RBP, L6)
        a.xor_rr(R11, R11)
        a.store(R11, RBP, L4)
        a.label("__dg_seg_l")
        self._gbase()
        a.load(R11, R10, G_SEG_COUNT)
        a.load(R9, RBP, L4)
        a.alu_rr("cmp", R9, R11)
        a.jcc("jge", "__dg_done")
        a.load(R8, RBP, L4)
        a.shift_imm("shl", R8, 3)
        a.load_idx(RSI, R10, R8, 1, G_SEGS)
        a.test_rr(RSI, RSI)
        a.jcc("je", "__dg_seg_next")
        a.store(RSI, RBP, L7)
        a.mov_rr(R8, RSI)
        a.mov_imm32(R11, GC_SEG_SIZE)
        a.alu_rr("add", R8, R11)
        a.store(R8, RBP, L8)
        a.label("__dg_blk_l")
        a.load(RDI, RBP, L7)
        a.load(R8, RBP, L8)
        a.alu_rr("cmp", RDI, R8)
        a.jcc("jge", "__dg_seg_next")
        a.load(R11, RDI, 0)
        a.alu_ri("and", R11, ~FREE_BIT)
        a.test_rr(R11, R11)
        a.jcc("je", "__dg_seg_next")
        a.mov_rr(RBX, R11)
        # ---- list-elems 完整性检查：标记的 list 其 elems 块必须也标记 ----
        a.load(R8, RDI, 8)
        a.mov_rr(R11, R8)
        a.mov_imm64(R9, MARK_BIT)
        a.test_rr(R11, R9)
        a.jcc("je", "__dg_check_done")
        a.mov_rr(R11, R8)
        a.alu_ri("and", R11, TAG_MASK)
        a.alu_ri("cmp", R11, TAG_LIST)
        a.jcc("jne", "__dg_check_done")
        a.load(RCX, RDI, 32)
        a.test_rr(RCX, RCX)
        a.jcc("je", "__dg_check_done")
        a.store(RCX, RBP, L1)                 # 保存 elems
        a.mov_rr(R11, RCX)
        a.alu_ri("sub", R11, 16)              # 期望块头 = elems-16
        a.store(R11, RBP, L5)
        a.call("__rt_find_block")
        a.store(RAX, RBP, L2)                 # actual
        a.mov_rr(R8, RAX)
        a.load(R11, RBP, L5)
        a.alu_rr("cmp", R8, R11)
        a.jcc("jne", "__dg_check_bad")        # find_block 返回错误块
        a.test_rr(RAX, RAX)
        a.jcc("je", "__dg_check_bad")
        a.load(R8, RAX, 8)
        a.mov_imm64(R9, MARK_BIT)
        a.test_rr(R8, R9)
        a.jcc("je", "__dg_check_bad")
        a.jmp("__dg_check_done")
        a.label("__dg_check_bad")
        a.lea_rip(R11, "__bad_gc")
        a.load(R8, R11, 0)
        a.jcc("jne", "__dg_check_done")       # 已记录过则跳过
        a.lea_rip(R11, "__gc_count")
        a.load(R8, R11, 0)
        a.lea_rip(R11, "__bad_gc")
        a.store(R8, R11, 0)
        a.lea_rip(R11, "__bad_elems")
        a.load(R8, RBP, L1)
        a.store(R8, R11, 0)
        a.lea_rip(R11, "__bad_expect")
        a.load(R8, RBP, L5)
        a.store(R8, R11, 0)
        a.lea_rip(R11, "__bad_actual")
        a.load(R8, RBP, L2)
        a.store(R8, R11, 0)
        a.jmp("__dg_check_done")
        a.label("__dg_check_done")
        a.load(R9, RBP, L9)
        a.load(R8, RBP, L6)
        a.alu_rr("cmp", R9, R8)
        a.jcc("jge", "__dg_skip_write")
        a.store(RDI, R9, 0)
        a.load(R11, RDI, 8)
        a.store(R11, R9, 8)
        a.store(RBX, R9, 16)
        a.alu_ri("add", R9, 24)
        a.store(R9, RBP, L9)
        a.label("__dg_skip_write")
        a.load(R9, RBP, L7)
        a.alu_rr("add", R9, RBX)
        a.store(R9, RBP, L7)
        a.jmp("__dg_blk_l")
        a.label("__dg_seg_next")
        a.load(R11, RBP, L4)
        a.alu_ri("add", R11, 1)
        a.store(R11, RBP, L4)
        a.jmp("__dg_seg_l")
        a.label("__dg_done")
        a.lea_rip(R11, "__diag")
        a.load(R9, RBP, L9)
        a.alu_rr("sub", R9, R11)
        a.mov_rr(RAX, R9)
        a.xor_rr(RDX, RDX)
        a.mov_imm32(R8, 24)
        a.udiv(R8)
        a.mov_rr(R9, RAX)
        a.lea_rip(R11, "__diag_n")
        a.store(R9, R11, 0)

        # ===== 第2次 GC 快照：块布局 + 全部根（供 Python 独立标记对拍） =====
        a.lea_rip(R11, "__gc_count")
        a.load(R11, R11, 0)
        a.mov_imm32(R8, 999999)
        a.alu_rr("cmp", R11, R8)
        a.jcc("jne", "__snap2_skip")
        # ---- 块布局：每段线性走块，记录 [block, hdr8]（16字节/条） ----
        a.lea_rip(R11, "__snap2")
        a.store(R11, RBP, L1)                  # 块 cursor
        a.xor_rr(R11, R11)
        a.store(R11, RBP, L2)                  # seg i
        a.label("__s2_seg_l")
        self._gbase()
        a.load(R11, R10, G_SEG_COUNT)
        a.load(R8, RBP, L2)
        a.alu_rr("cmp", R8, R11)
        a.jcc("jge", "__s2_seg_done")
        a.mov_rr(R11, R8)
        a.shift_imm("shl", R11, 3)
        a.load_idx(R11, R10, R11, 1, G_SEGS)   # seg
        a.test_rr(R11, R11)
        a.jcc("je", "__s2_seg_next")
        a.store(R11, RBP, L3)                  # blk = seg
        a.mov_rr(R8, R11)
        a.mov_imm32(R9, GC_SEG_SIZE)
        a.alu_rr("add", R8, R9)
        a.store(R8, RBP, L4)                   # seg end
        a.label("__s2_blk_l")
        # 容量边界：cursor(L1) 到达数组末尾则只推进 blk、不写入
        a.lea_rip(R8, "__snap2")
        a.alu_ri("add", R8, 32768)
        a.load(R9, RBP, L1)
        a.alu_rr("cmp", R9, R8)
        a.jcc("jae", "__s2_blk_full")
        a.load(R11, RBP, L3)
        a.load(R8, RBP, L4)
        a.alu_rr("cmp", R11, R8)
        a.jcc("jge", "__s2_seg_next")
        a.load(R9, R11, 0)
        a.mov_imm64(R8, ~FREE_BIT & 0xFFFFFFFFFFFFFFFF)
        a.alu_rr("and", R9, R8)                # size
        a.test_rr(R9, R9)
        a.jcc("je", "__s2_seg_next")           # size=0 停止本帧
        a.load(R8, RBP, L1)                    # cursor
        a.store(R11, R8, 0)                    # [cur]=block
        a.store(R9, R8, 8)                     # [cur+8]=size
        a.load(R9, R11, 8)
        a.store(R9, R8, 16)                    # [cur+16]=hdr8
        a.alu_ri("add", R8, 24)
        a.store(R8, RBP, L1)                   # cursor += 24
        a.load(R11, RBP, L3)
        a.load(R9, R11, 0)
        a.mov_imm64(R8, ~FREE_BIT & 0xFFFFFFFFFFFFFFFF)
        a.alu_rr("and", R9, R8)
        a.alu_rr("add", R11, R9)
        a.store(R11, RBP, L3)                  # blk += size
        a.jmp("__s2_blk_l")
        a.label("__s2_blk_full")
        a.load(R11, RBP, L3)
        a.load(R9, R11, 0)
        a.mov_imm64(R8, ~FREE_BIT & 0xFFFFFFFFFFFFFFFF)
        a.alu_rr("and", R9, R8)
        a.alu_rr("add", R11, R9)
        a.store(R11, RBP, L3)                  # 满：只推进 blk，不写入
        a.jmp("__s2_blk_l")
        a.label("__s2_seg_next")
        a.load(R11, RBP, L2)
        a.alu_ri("add", R11, 1)
        a.store(R11, RBP, L2)
        a.jmp("__s2_seg_l")
        a.label("__s2_seg_done")
        a.lea_rip(R11, "__snap2")
        a.load(R8, RBP, L1)
        a.alu_rr("sub", R8, R11)
        a.mov_rr(RAX, R8)
        a.mov_imm32(R9, 24)
        a.xor_rr(RDX, RDX)
        a.udiv(R9)
        a.lea_rip(R11, "__snap2_n")
        a.store(RAX, R11, 0)
        # ---- 完整段内容快照：复制 G_SEGS[0] 的 65536 字节 ----
        self._gbase()
        a.xor_rr(R11, R11)
        a.load_idx(R11, R10, R11, 1, G_SEGS)        # seg0
        a.lea_rip(R8, "__snap2_seg")
        a.store(R11, R8, 0)
        a.push(RSI)
        a.push(RDI)
        a.mov_rr(RSI, R11)
        a.lea_rip(RDI, "__snap2_mem")
        a.mov_imm32(RCX, GC_SEG_SIZE)
        a.rep_movsb()
        a.pop(RDI)
        a.pop(RSI)
        # ---- 根：R12-R15 + 全局槽 + 栈（8字节/条，记录原始值） ----
        a.lea_rip(R11, "__snap2_r")
        a.store(R11, RBP, L5)                  # root cursor
        a.store(R12, R11, 0)
        a.store(R13, R11, 8)
        a.store(R14, R11, 16)
        a.store(R15, R11, 24)
        a.alu_ri("add", R11, 32)
        a.store(R11, RBP, L5)
        if self.n_mod_globals > 0:
            a.lea_rip(R11, MOD_G_SYM)
            a.store(R11, RBP, L6)               # g cursor
            a.mov_imm32(R11, self.n_mod_globals)
            a.store(R11, RBP, L7)               # remaining
            a.label("__s2_g_l")
            a.load(R11, RBP, L7)
            a.test_rr(R11, R11)
            a.jcc("je", "__s2_g_done")
            a.lea_rip(R8, "__snap2_r")
            a.alu_ri("add", R8, 32768)
            a.load(R11, RBP, L5)
            a.alu_rr("cmp", R11, R8)
            a.jcc("jae", "__s2_g_done")
            a.load(R8, RBP, L6)
            a.load(R9, R8, 0)
            a.load(R11, RBP, L5)
            a.store(R9, R11, 0)
            a.alu_ri("add", R11, 8)
            a.store(R11, RBP, L5)               # root cursor += 8
            a.alu_ri("add", R8, 8)
            a.store(R8, RBP, L6)
            a.load(R11, RBP, L7)
            a.alu_ri("sub", R11, 1)
            a.store(R11, RBP, L7)
            a.jmp("__s2_g_l")
            a.label("__s2_g_done")
        # 栈：当前 RSP -> G_STACKBASE
        a.mov_rr(R11, RSP)
        a.store(R11, RBP, L6)                   # sp cursor
        a.label("__s2_st_l")
        self._gbase()
        a.load(R8, R10, G_STACKBASE)
        a.load(R11, RBP, L6)
        a.alu_rr("cmp", R11, R8)
        a.jcc("jge", "__s2_st_done")
        a.lea_rip(R8, "__snap2_r")
        a.alu_ri("add", R8, 32768)
        a.load(R11, RBP, L5)
        a.alu_rr("cmp", R11, R8)
        a.jcc("jae", "__s2_st_done")
        a.load(R11, RBP, L6)
        a.load(R9, R11, 0)
        a.load(R8, RBP, L5)
        a.store(R9, R8, 0)
        a.alu_ri("add", R8, 8)
        a.store(R8, RBP, L5)
        a.alu_ri("add", R11, 8)
        a.store(R11, RBP, L6)
        a.jmp("__s2_st_l")
        a.label("__s2_st_done")
        a.lea_rip(R11, "__snap2_r")
        a.load(R8, RBP, L5)
        a.alu_rr("sub", R8, R11)
        a.mov_rr(RAX, R8)
        a.mov_imm32(R9, 8)
        a.xor_rr(RDX, RDX)
        a.udiv(R9)
        a.lea_rip(R11, "__snap2_rn")
        a.store(RAX, R11, 0)
        a.label("__snap2_skip")

        # ---------- 阶段 3：sweep，重建空闲链表（段内合并） ----------
        a.xor_rr(R11, R11)
        a.store(R11, R10, G_FREE)
        a.xor_rr(R11, R11)
        a.store(R11, RBP, L4)              # seg idx = 0
        a.label("__gc3_seg_l")
        self._gbase()
        a.load(R11, R10, G_SEG_COUNT)
        a.load(R9, RBP, L4)
        a.alu_rr("cmp", R9, R11)
        a.jcc("jge", "__gc3_all_done")
        a.mov_rr(R8, R9)
        a.shift_imm("shl", R8, 3)
        a.load_idx(R11, R10, R8, 1, G_SEGS)
        a.store(R11, RBP, L5)              # seg base
        a.mov_imm32(R9, GC_SEG_SIZE)
        a.alu_rr("add", R11, R9)
        a.store(R11, RBP, L6)              # seg end
        a.load(R11, RBP, L5)
        a.store(R11, RBP, L7)              # cursor = seg
        a.label("__gc3_blk_l")
        a.load(R11, RBP, L7)
        a.load(R9, RBP, L6)
        a.alu_rr("cmp", R11, R9)
        a.jcc("jge", "__gc3_seg_next")
        a.load(RSI, RBP, L7)               # rsi = block
        a.load(R11, RSI, 0)
        a.alu_ri("and", R11, ~FREE_BIT)
        a.test_rr(R11, R11)
        a.jcc("je", "__gc3_seg_next")
        a.mov_rr(RBX, R11)                 # rbx = size
        a.load(R11, RSI, 8)
        a.mov_imm64(R9, MARK_BIT)
        a.alu_rr("and", R11, R9)
        a.test_rr(R11, R11)
        a.jcc("jne", "__gc3_alive")
        # mark==0：次数门控（GC_KEEP_AFTER 之后的 GC 不回收，仅诊断二分用）
        a.lea_rip(R8, "__gc_count")
        a.load(R8, R8, 0)
        a.mov_imm32(R9, GC_KEEP_AFTER)
        a.alu_rr("cmp", R8, R9)
        a.jcc("jg", "__gc3_alive")
        a.jmp("__gc3_free")
        a.label("__gc3_alive")
        # 存活块：清 FREE、清 mark
        a.load(R11, RSI, 0)
        a.alu_ri("and", R11, ~FREE_BIT)
        a.store(R11, RSI, 0)
        a.load(R11, RSI, 8)
        a.mov_imm64(R9, ~MARK_BIT & 0xFFFFFFFFFFFFFFFF)
        a.alu_rr("and", R11, R9)
        a.store(R11, RSI, 8)
        a.load(R11, RBP, L7)
        a.alu_rr("add", R11, RBX)
        a.store(R11, RBP, L7)
        a.jmp("__gc3_blk_l")
        a.label("__gc3_free")
        # 诊断：仅第 2 次 GC，记录被回收块地址（不经过 find_block）
        a.lea_rip(R8, "__gc_count")
        a.load(R8, R8, 0)
        a.mov_imm32(R9, 2)
        a.alu_rr("cmp", R8, R9)
        a.jcc("jne", "__fr2_skip")
        a.lea_rip(R8, "__freed2_n")
        a.load(R9, R8, 0)
        a.alu_ri("cmp", R9, 1024)
        a.jcc("jae", "__freed2_skip")
        a.lea_rip(R11, "__freed2")
        a.store_idx(RSI, R11, R9, 8, 0)
        a.alu_ri("add", R9, 1)
        a.lea_rip(R8, "__freed2_n")
        a.store(R9, R8, 0)
        a.label("__freed2_skip")
        a.label("__fr2_skip")
        a.mov_rr(RDI, RSI)
        a.alu_rr("add", RDI, RBX)          # nxt = block + size
        a.label("__gc3_merge_l")
        a.load(R11, RBP, L6)
        a.alu_rr("cmp", RDI, R11)
        a.jcc("jge", "__gc3_merge_done")
        a.load(R11, RDI, 8)
        a.mov_imm64(R9, MARK_BIT)
        a.alu_rr("and", R11, R9)
        a.test_rr(R11, R11)
        a.jcc("jne", "__gc3_merge_done")   # 相邻块存活，停止
        a.load(R11, RDI, 0)
        a.alu_ri("and", R11, ~FREE_BIT)
        a.test_rr(R11, R11)
        a.jcc("je", "__gc3_merge_done")   # 未分配零块（size=0），停止
        a.alu_rr("add", RBX, R11)          # total += ns
        a.alu_rr("add", RDI, R11)          # nxt += ns
        a.jmp("__gc3_merge_l")
        a.label("__gc3_merge_done")
        a.mov_rr(R11, RBX)
        a.alu_ri("or", R11, FREE_BIT)
        a.store(R11, RSI, 0)               # 合并块 size|FREE
        a.load(R11, R10, G_FREE)
        a.store(R11, RSI, 8)               # next = old head
        a.store(RSI, R10, G_FREE)          # head = block
        a.store(RDI, RBP, L7)              # cursor = nxt
        a.jmp("__gc3_blk_l")
        a.label("__gc3_seg_next")
        a.load(R11, RBP, L4)
        a.alu_ri("add", R11, 1)
        a.store(R11, RBP, L4)
        a.jmp("__gc3_seg_l")
        a.label("__gc3_all_done")

        # ---------- 阶段 4：大对象 sweep（回收未标记块，压缩 LOS 数组） ----------
        a.xor_rr(R11, R11)
        a.store(R11, RBP, L2)                    # w = 0（写位置）
        a.xor_rr(R11, R11)
        a.store(R11, RBP, L1)                    # r = 0（读位置）
        a.label("__gc4_l")
        self._gbase()
        a.load(R11, R10, G_LOS_COUNT)
        a.load(R9, RBP, L1)
        a.alu_rr("cmp", R9, R11)
        a.jcc("jge", "__gc4_fin")
        a.mov_rr(R8, R9)
        a.shift_imm("shl", R8, 3)
        a.load_idx(RDI, R10, R8, 1, G_LOS)       # block = LOS[r]
        a.store(RDI, RBP, L3)
        a.test_rr(RDI, RDI)
        a.jcc("je", "__gc4_adv")
        a.load(R11, RDI, 8)                      # tag
        a.mov_imm64(R8, MARK_BIT)
        a.test_rr(R11, R8)
        a.jcc("je", "__gc4_free")
        # 存活：清 mark，压缩到 LOS[w]
        a.load(R11, RDI, 8)
        a.mov_imm64(R8, ~MARK_BIT & 0xFFFFFFFFFFFFFFFF)
        a.alu_rr("and", R11, R8)
        a.store(R11, RDI, 8)
        self._gbase()
        a.load(R11, RBP, L2)
        a.mov_rr(R8, R11)
        a.shift_imm("shl", R8, 3)
        a.load(RDI, RBP, L3)
        a.store_idx(RDI, R10, R8, 1, G_LOS)
        a.alu_ri("add", R11, 1)
        a.store(R11, RBP, L2)
        a.jmp("__gc4_adv")
        a.label("__gc4_free")
        if self.target == "linux":
            # munmap(block, [block].size)，与 mmap 配对，不引入 VirtualFree 导入
            from . import linux_rt
            a.load(R12, RDI, 0)                  # len = block.size
            linux_rt.emit_munmap(a, RDI, R12)
        else:
            # VirtualFree(block, 0, MEM_RELEASE)
            a.mov_rr(RCX, RDI)
            a.xor_rr(RDX, RDX)
            a.mov_imm32(R8, MEM_RELEASE)
            a.call_rip("VirtualFree")
        a.label("__gc4_adv")
        a.load(R11, RBP, L1)
        a.alu_ri("add", R11, 1)
        a.store(R11, RBP, L1)
        a.jmp("__gc4_l")
        a.label("__gc4_fin")
        # 重设 count=w，并把 w 之后的残留槽清零，杜绝悬空指针
        self._gbase()
        a.load(R11, RBP, L2)
        a.store(R11, R10, G_LOS_COUNT)
        a.label("__gc4_zl")
        a.mov_imm32(R9, G_LOS_SLOTS)
        a.alu_rr("cmp", R11, R9)
        a.jcc("jge", "__gc4_done")
        a.mov_rr(R8, R11)
        a.shift_imm("shl", R8, 3)
        a.xor_rr(R9, R9)
        a.store_idx(R9, R10, R8, 1, G_LOS)
        a.alu_ri("add", R11, 1)
        a.jmp("__gc4_zl")
        a.label("__gc4_done")

        # ===== 悬空根检测：扫描全局槽与栈，找出指向已回收块(FREE_BIT)的根 =====
        # 每条记录 16 字节：[悬空指针, 根地址]
        a.lea_rip(R11, "__dangling")
        a.store(R11, RBP, L9)                    # 写指针
        a.xor_rr(R11, R11)
        a.lea_rip(R8, "__dangling_n")
        a.store(R11, R8, 0)

        def _check_candidate(label_next):
            # RCX 已为候选指针；若 find_block 命中且块带 FREE_BIT，则记录
            a.call("__rt_find_block")
            a.test_rr(RAX, RAX)
            a.jcc("je", label_next)
            a.load(R11, RAX, 0)
            a.mov_imm64(R8, FREE_BIT)
            a.alu_rr("and", R11, R8)
            a.test_rr(R11, R11)
            a.jcc("je", label_next)
            a.lea_rip(R8, "__dangling_n")
            a.load(R9, R8, 0)                    # n
            a.alu_ri("cmp", R9, 512)
            a.jcc("jae", label_next)
            a.mov_rr(R11, R9)
            a.alu_rr("add", R11, R11)            # 2n
            a.lea_rip(R8, "__dangling")
            a.load(RCX, RBP, L6)                 # 悬空指针
            a.store_idx(RCX, R8, R11, 8, 0)
            a.load(RCX, RBP, L5)                 # 根地址
            a.store_idx(RCX, R8, R11, 8, 8)
            a.alu_ri("add", R9, 1)
            a.lea_rip(R8, "__dangling_n")
            a.store(R9, R8, 0)

        # ---- 扫描 __mod_globals ----
        a.lea_rip(R11, MOD_G_SYM)
        a.store(R11, RBP, L8)
        a.mov_imm32(R11, self.n_mod_globals)
        a.store(R11, RBP, L7)
        a.label("__dang_g_l")
        a.load(R11, RBP, L7)
        a.test_rr(R11, R11)
        a.jcc("je", "__dang_g_done")
        a.load(R11, RBP, L8)
        a.load(R8, R11, 0)
        a.mov_rr(RCX, R8)
        a.store(R8, RBP, L6)                     # 候选指针
        a.store(R11, RBP, L5)                    # 根地址（槽地址）
        _check_candidate("__dang_g_next")
        a.label("__dang_g_next")
        a.load(R11, RBP, L8)
        a.alu_ri("add", R11, 8)
        a.store(R11, RBP, L8)
        a.load(R11, RBP, L7)
        a.alu_ri("sub", R11, 1)
        a.store(R11, RBP, L7)
        a.jmp("__dang_g_l")
        a.label("__dang_g_done")

        # ---- 扫描当前栈（当前 RSP -> G_STACKBASE）----
        a.mov_rr(R11, RSP)
        a.store(R11, RBP, L8)
        a.load(R11, R10, G_STACKBASE)
        a.store(R11, RBP, L7)
        a.label("__dang_s_l")
        a.load(R11, RBP, L8)
        a.load(R8, RBP, L7)
        a.alu_rr("cmp", R11, R8)
        a.jcc("jge", "__dang_s_done")
        a.load(R8, R11, 0)
        a.mov_rr(RCX, R8)
        a.store(R8, RBP, L6)                     # 候选指针
        a.load(R8, RBP, L8)
        a.store(R8, RBP, L5)                     # 根地址（栈槽地址）
        _check_candidate("__dang_s_next")
        a.label("__dang_s_next")
        a.load(R11, RBP, L8)
        a.alu_ri("add", R11, 8)
        a.store(R11, RBP, L8)
        a.jmp("__dang_s_l")
        a.label("__dang_s_done")

        self._epilogue()

    # ============================================================
    # list
    # ============================================================
    def _list_new(self):
        a = self.a
        a.label("__rt_list_new")
        self._prologue()
        a.store(RCX, RBP, L1)                   # cap
        # 先建 elems（TAG_RAW，GC 阶段2 不遍历），消除半构造 list 暴露给 GC 的窗口。
        a.load(RCX, RBP, L1)
        a.shift_imm("shl", RCX, 3)
        a.mov_imm32(RDX, TAG_RAW)
        a.call("__rt_gc_alloc")                 # elems
        a.store(RAX, RBP, L2)                   # L2 暂存 elems
        # 再建 list 块，返回后立即完整初始化（中间无 gc_alloc）。
        a.mov_imm32(RCX, LIST_BYTES)
        a.mov_imm32(RDX, TAG_LIST)
        a.call("__rt_gc_alloc")
        a.mov_rr(RBX, RAX)
        a.load(R11, RBP, L1)
        a.store(R11, RBX, LIST_LEN)
        a.store(R11, RBX, LIST_CAP)
        a.load(R11, RBP, L2)
        a.store(R11, RBX, LIST_ELEMS)
        a.mov_rr(RAX, RBX)
        self._epilogue()

    def _list_get(self):
        a = self.a
        a.label("__rt_list_get")
        self._prologue()
        a.store(RCX, RBP, L1)                   # list
        a.store(RDX, RBP, L2)                   # idx
        a.load(R11, RCX, LIST_LEN)
        a.load(R9, RBP, L2)
        a.alu_rr("cmp", R9, R11)
        a.jcc("jae", "__lg_bad")
        a.test_rr(R9, R9)
        a.jcc("js", "__lg_bad")
        a.load(RSI, RCX, LIST_ELEMS)
        a.mov_rr(R8, R9)
        a.shift_imm("shl", R8, 3)
        a.load_idx(RAX, RSI, R8, 1, 0)
        self._epilogue()
        a.label("__lg_bad")
        a.lea_rip(RCX, M_INDEX)
        a.call("__rt_abort")

    def _list_set(self):
        # 初始化直写（不检查）
        a = self.a
        a.label("__rt_list_set")
        self._prologue()
        a.store(R8, RBP, L1)                    # val
        a.load(RSI, RCX, LIST_ELEMS)
        a.mov_rr(R9, RDX)
        a.shift_imm("shl", R9, 3)
        a.load(R8, RBP, L1)
        a.store_idx(R8, RSI, R9, 1, 0)
        self._epilogue()

    def _list_store(self):
        # SETINDEX，边界检查
        a = self.a
        a.label("__rt_list_store")
        self._prologue()
        a.store(R8, RBP, L1)
        a.load(R11, RCX, LIST_LEN)
        a.alu_rr("cmp", RDX, R11)
        a.jcc("jae", "__ls_bad")
        a.test_rr(RDX, RDX)
        a.jcc("js", "__ls_bad")
        a.load(RSI, RCX, LIST_ELEMS)
        a.mov_rr(R9, RDX)
        a.shift_imm("shl", R9, 3)
        a.load(R8, RBP, L1)
        a.store_idx(R8, RSI, R9, 1, 0)
        self._epilogue()
        a.label("__ls_bad")
        a.lea_rip(RCX, M_INDEX)
        a.call("__rt_abort")

    def _list_append(self):
        a = self.a
        a.label("__rt_list_append")
        self._prologue()
        a.store(RDX, RBP, L1)                   # val
        a.store(RCX, RBP, L2)                   # list
        a.load(R11, RCX, LIST_LEN)
        a.load(R9, RCX, LIST_CAP)
        a.alu_rr("cmp", R11, R9)
        a.jcc("jl", "__la_nogrow")
        a.mov_rr(R8, R9)
        a.shift_imm("shl", R8, 1)
        a.mov_imm32(R11, 4)
        a.alu_rr("cmp", R8, R11)
        a.jcc("jge", "__la_capok")
        a.mov_imm32(R8, 4)
        a.label("__la_capok")
        a.store(R8, RBP, L3)                    # newcap
        a.mov_rr(RCX, R8)
        a.shift_imm("shl", RCX, 3)
        a.mov_imm32(RDX, TAG_RAW)
        a.call("__rt_gc_alloc")                 # new elems
        a.store(RAX, RBP, L4)
        a.load(RBX, RBP, L2)
        a.load(RSI, RBX, LIST_ELEMS)
        a.load(R9, RBX, LIST_CAP)
        a.load(RDI, RBP, L4)
        a.mov_rr(RCX, R9)
        a.rep_movsq()
        a.load(RBX, RBP, L2)
        a.load(R11, RBP, L3)
        a.store(R11, RBX, LIST_CAP)
        a.load(RAX, RBP, L4)
        a.store(RAX, RBX, LIST_ELEMS)
        a.label("__la_nogrow")
        a.load(RBX, RBP, L2)
        a.load(R11, RBX, LIST_LEN)
        a.load(RSI, RBX, LIST_ELEMS)
        a.mov_rr(R9, R11)
        a.shift_imm("shl", R9, 3)
        a.load(R8, RBP, L1)
        a.store_idx(R8, RSI, R9, 1, 0)
        a.alu_ri("add", R11, 1)
        a.store(R11, RBX, LIST_LEN)
        self._epilogue()

    def _list_len(self):
        a = self.a
        a.label("__rt_list_len")
        self._prologue()
        a.load(RAX, RCX, LIST_LEN)
        self._epilogue()

    # ============================================================
    # range：RCX=start, RDX=end, R8=step → RAX=整数列表
    # 复用 list_new(0) + list_append，按 step 方向循环
    # ============================================================
    def _range(self):
        a = self.a
        a.label("__rt_range")
        self._prologue()
        a.store(RCX, RBP, L1)                    # cur
        a.store(RDX, RBP, L2)                    # end
        a.store(R8, RBP, L3)                     # step
        a.test_rr(R8, R8)
        a.jcc("je", "__rng_step0")
        a.xor_rr(RCX, RCX)
        a.call("__rt_list_new")                  # 空列表
        a.store(RAX, RBP, L4)
        a.label("__rng_loop")
        a.load(R9, RBP, L1)                      # cur
        a.load(R10, RBP, L2)                     # end
        a.load(R11, RBP, L3)                     # step
        a.test_rr(R11, R11)
        a.jcc("js", "__rng_neg")
        a.alu_rr("cmp", R9, R10)                 # step>0：cur < end
        a.jcc("jge", "__rng_done")
        a.jmp("__rng_append")
        a.label("__rng_neg")
        a.alu_rr("cmp", R9, R10)                 # step<0：cur > end
        a.jcc("jle", "__rng_done")
        a.label("__rng_append")
        a.load(RCX, RBP, L4)                     # list
        a.mov_rr(RDX, R9)                        # val = cur
        a.call("__rt_list_append")
        a.load(R9, RBP, L1)                      # cur += step
        a.load(R11, RBP, L3)
        a.alu_rr("add", R9, R11)
        a.store(R9, RBP, L1)
        a.jmp("__rng_loop")
        a.label("__rng_done")
        a.load(RAX, RBP, L4)
        self._epilogue()
        a.label("__rng_step0")
        a.lea_rip(RCX, M_STEP)
        a.call("__rt_abort")

    def _iter_new(self):
        # RCX=list -> RAX=迭代器（list 指针 + 索引 0）
        a = self.a
        a.label("__rt_iter_new")
        self._prologue()
        a.store(RCX, RBP, L1)                    # list
        a.mov_imm32(RCX, ITER_BYTES)
        a.mov_imm32(RDX, TAG_RAW)
        a.call("__rt_gc_alloc")
        a.store(RAX, RBP, L2)                    # iter
        a.load(RCX, RBP, L1)
        a.load(RBX, RBP, L2)
        a.store(RCX, RBX, ITER_LIST)             # iter.list = list
        a.xor_rr(R11, R11)
        a.store(R11, RBX, ITER_IDX)              # iter.idx = 0
        a.mov_rr(RAX, RBX)
        self._epilogue()

    def _str_new(self):
        # RCX=src -> RAX=堆 str
        a = self.a
        a.label("__rt_str_new")
        self._prologue()
        a.store(RCX, RBP, L1)                   # src
        a.call("__rt_strlen")
        a.store(RAX, RBP, L2)                   # len
        a.load(RCX, RBP, L2)
        a.mov_imm32(RDX, TAG_STR)
        a.call("__rt_gc_alloc")                 # dst
        a.store(RAX, RBP, L3)
        a.load(RSI, RBP, L1)
        a.load(RDI, RBP, L3)
        a.load(RCX, RBP, L2)
        a.rep_movsb()
        a.load(RDI, RBP, L3)
        a.load(R9, RBP, L2)
        a.xor_rr(R8, R8)
        a.store_byte_idx(R8, RDI, R9, 1, 0)
        a.load(RAX, RBP, L3)
        self._epilogue()

    # ============================================================
    # dict：开放寻址哈希表（线性探测），槽 24 字节（key/val/state）
    # cap 始终为 2 的幂，哈希取模用 and；负载因子 50% 扩容
    # ============================================================
    def _dict_new(self):
        # RCX=cap 提示 -> RAX=dict
        a = self.a
        a.label("__rt_dict_new")
        self._prologue()
        a.alu_ri("cmp", RCX, DICT_MIN_CAP)
        a.jcc("jge", "__dn_capok")
        a.mov_imm32(RCX, DICT_MIN_CAP)
        a.label("__dn_capok")
        a.store(RCX, RBP, L1)                    # cap
        # 先分配并清零 slots（TAG_RAW，GC 阶段2 不遍历其子字段）。
        # 旧实现先建 dict 块、再建 slots，第二次 gc_alloc 若触发 GC，半构造
        # dict（tag=3 但 COUNT/CAP/SLOTS 未初始化）会被保守栈扫描标记并遍历，
        # 垃圾 SLOTS 指针导致越界。先建 RAW slots 即可消除该半构造窗口。
        a.load(RCX, RBP, L1)
        a.mov_imm32(R11, SLOT_BYTES)
        a.imul_rr(RCX, R11)                      # cap*24
        a.mov_imm32(RDX, TAG_RAW)
        a.call("__rt_gc_alloc")                  # slots
        a.store(RAX, RBP, L3)
        a.mov_rr(RDI, RAX)                       # 清零 slots（cap*3 qword）
        a.xor_rr(RAX, RAX)
        a.load(RCX, RBP, L1)
        a.mov_imm32(R11, 3)
        a.imul_rr(RCX, R11)
        a.rep_stosq()
        # 再分配 dict 块，返回后立即完整初始化（中间无 gc_alloc，不存在半构造）。
        a.mov_imm32(RCX, DICT_BYTES)
        a.mov_imm32(RDX, TAG_DICT)
        a.call("__rt_gc_alloc")                  # dict 块
        a.mov_rr(RBX, RAX)
        a.xor_rr(R11, R11)
        a.store(R11, RBX, DICT_COUNT)
        a.load(R11, RBP, L1)
        a.store(R11, RBX, DICT_CAP)
        a.load(R11, RBP, L3)
        a.store(R11, RBX, DICT_SLOTS)
        a.mov_rr(RAX, RBX)
        self._epilogue()

    def _hash(self):
        # RCX=key -> RAX=hash（字符串 FNV-1a；整数/对象 splitmix64 混合）
        a = self.a
        a.label("__rt_hash")
        self._prologue()
        a.store(RCX, RBP, L1)                    # key
        a.call("__rt_find_block")
        a.test_rr(RAX, RAX)
        a.jcc("je", "__h_chk_static")
        a.load(R11, RAX, 8)
        a.alu_ri("and", R11, TAG_MASK)
        a.alu_ri("cmp", R11, TAG_STR)
        a.jcc("jne", "__h_use_ptr")
        a.lea_mem(RSI, RAX, HDR)                # GC 堆字符串：数据 = 块+16
        a.jmp("__h_fnv")
        a.label("__h_chk_static")
        # find_block=0：整数/指针 与 静态字符串字面量都无 GC 块，
        # 用 rdata 字符串区 [__rstr_begin, __rstr_end) 区分，使静态串与
        # GC 堆串一样走 FNV 内容哈希，dict 开放寻址才能按内容命中。
        a.load(RCX, RBP, L1)
        a.lea_rip(R10, "__rstr_begin")
        a.alu_rr("cmp", RCX, R10)
        a.jcc("jb", "__h_use_key")
        a.lea_rip(R11, "__rstr_end")
        a.alu_rr("cmp", RCX, R11)
        a.jcc("jae", "__h_use_key")
        a.mov_rr(RSI, RCX)                      # 静态字符串：数据 = key
        a.label("__h_fnv")
        a.mov_imm64(R9, 14695981039346656037)    # FNV offset basis
        a.label("__h_str_l")
        a.load_byte(R8, RSI, 0)
        a.test_rr(R8, R8)
        a.jcc("je", "__h_str_done")
        a.xor_rr(R9, R8)
        a.mov_imm64(R10, 1099511628211)         # FNV prime
        a.imul_rr(R9, R10)
        a.alu_ri("add", RSI, 1)
        a.jmp("__h_str_l")
        a.label("__h_str_done")
        a.mov_rr(RAX, R9)
        self._epilogue()
        a.label("__h_use_key")
        a.load(R8, RBP, L1)
        a.jmp("__h_mix")
        a.label("__h_use_ptr")
        a.mov_rr(R8, RAX)
        a.label("__h_mix")                        # splitmix64 finalizer
        a.mov_rr(R9, R8)
        a.mov_rr(R10, R8)
        a.shift_imm("shr", R10, 30)
        a.xor_rr(R9, R10)
        a.mov_imm64(R10, 0xbf58476d1ce4e5b9)
        a.imul_rr(R9, R10)
        a.mov_rr(R10, R9)
        a.shift_imm("shr", R10, 27)
        a.xor_rr(R9, R10)
        a.mov_imm64(R10, 0x94d049bb133111eb)
        a.imul_rr(R9, R10)
        a.mov_rr(R10, R9)
        a.shift_imm("shr", R10, 31)
        a.xor_rr(R9, R10)
        a.mov_rr(RAX, R9)
        self._epilogue()

    def _dict_find_slot(self):
        # RCX=dict, RDX=key -> RAX=槽基址, R9=found(1 占用 / 0 可插入)
        a = self.a
        a.label("__rt_dict_find_slot")
        self._prologue()
        a.store(RCX, RBP, L1)                    # dict
        a.store(RDX, RBP, L2)                    # key
        a.mov_rr(RCX, RDX)
        a.call("__rt_hash")
        a.store(RAX, RBP, L3)                    # hash
        a.load(R10, RBP, L1)
        a.load(R11, R10, DICT_CAP)
        a.store(R11, RBP, L4)                    # cap
        a.load(R11, R10, DICT_SLOTS)
        a.store(R11, RBP, L5)                    # slots
        a.load(R10, RBP, L3)                     # idx = hash & (cap-1)
        a.load(R11, RBP, L4)
        a.alu_ri("sub", R11, 1)
        a.alu_rr("and", R10, R11)
        a.store(R10, RBP, L6)
        a.xor_rr(R11, R11)
        a.store(R11, RBP, L7)                    # first tomb = 0
        a.load(R11, RBP, L4)
        a.store(R11, RBP, L8)                    # steps = cap
        a.label("__fs_l")
        a.load(R10, RBP, L6)                     # 槽基址 = slots + idx*24
        a.mov_imm32(R11, SLOT_BYTES)
        a.imul_rr(R10, R11)
        a.load(R11, RBP, L5)
        a.alu_rr("add", R10, R11)
        a.store(R10, RBP, L9)
        a.load(R9, R10, SLOT_STATE)             # state
        a.alu_ri("cmp", R9, STATE_EMPTY)
        a.jcc("je", "__fs_empty")
        a.alu_ri("cmp", R9, STATE_TOMB)
        a.jcc("je", "__fs_tomb")
        a.load(R8, R10, SLOT_KEY)               # USED：槽 key
        a.load(R11, RBP, L2)
        a.alu_rr("cmp", R8, R11)
        a.jcc("je", "__fs_match")               # 指针相同 -> 同一对象，必匹配
        # 指针不同：只要能确定任一 key 是字符串（GC 堆 tag=STR），即按内容比较。
        # 只读字符串字面量无 GC 块，find_block 对其返回 0，故分别探测槽 key 与
        # 查找 key，任一识别为 STR 即走 str_eq（str_eq 对只读/GC 串均有效）。
        a.load(RCX, R10, SLOT_KEY)              # 探测槽 key
        a.call("__rt_find_block")
        a.test_rr(RAX, RAX)
        a.jcc("je", "__fs_chk_lk")
        a.load(R11, RAX, 8)
        a.alu_ri("and", R11, TAG_MASK)
        a.alu_ri("cmp", R11, TAG_STR)
        a.jcc("je", "__fs_do_eq")
        a.label("__fs_chk_lk")
        a.load(RCX, RBP, L2)                    # 探测查找 key
        a.call("__rt_find_block")
        a.test_rr(RAX, RAX)
        a.jcc("je", "__fs_advance")
        a.load(R11, RAX, 8)
        a.alu_ri("and", R11, TAG_MASK)
        a.alu_ri("cmp", R11, TAG_STR)
        a.jcc("jne", "__fs_advance")
        a.label("__fs_do_eq")
        a.load(RCX, RBP, L9)                    # 两个字符串，比较内容
        a.load(RCX, RCX, SLOT_KEY)
        a.load(RDX, RBP, L2)
        a.call("__rt_str_eq")
        a.test_rr(RAX, RAX)
        a.jcc("je", "__fs_advance")
        a.label("__fs_match")
        a.mov_imm32(R9, 1)
        a.load(RAX, RBP, L9)
        self._epilogue()
        a.label("__fs_tomb")
        a.load(R11, RBP, L7)
        a.test_rr(R11, R11)
        a.jcc("jne", "__fs_advance")
        a.load(R11, RBP, L9)
        a.store(R11, RBP, L7)
        a.jmp("__fs_advance")
        a.label("__fs_empty")
        a.mov_imm32(R9, 0)
        a.load(R11, RBP, L7)
        a.test_rr(R11, R11)
        a.jcc("je", "__fs_empty_use")
        a.mov_rr(RAX, R11)
        self._epilogue()
        a.label("__fs_empty_use")
        a.load(RAX, RBP, L9)
        self._epilogue()
        a.label("__fs_advance")
        a.load(R10, RBP, L6)                     # idx=(idx+1)&(cap-1)
        a.alu_ri("add", R10, 1)
        a.load(R11, RBP, L4)
        a.alu_ri("sub", R11, 1)
        a.alu_rr("and", R10, R11)
        a.store(R10, RBP, L6)
        a.load(R11, RBP, L8)
        a.alu_ri("sub", R11, 1)
        a.store(R11, RBP, L8)
        a.jcc("jle", "__fs_exhausted")
        a.jmp("__fs_l")
        a.label("__fs_exhausted")
        a.mov_imm32(R9, 0)
        a.load(R11, RBP, L7)
        a.test_rr(R11, R11)
        a.jcc("jne", "__fs_ex_tomb")
        a.load(R11, RBP, L9)
        a.label("__fs_ex_tomb")
        a.mov_rr(RAX, R11)
        self._epilogue()

    def _dict_get(self):
        # RCX=dict, RDX=key -> RAX=val（找不到 abort，对应 E1004）
        a = self.a
        a.label("__rt_dict_get")
        self._prologue()
        a.call("__rt_dict_find_slot")
        a.test_rr(R9, R9)
        a.jcc("je", "__dg_bad")
        a.load(RAX, RAX, SLOT_VAL)
        self._epilogue()
        a.label("__dg_bad")
        a.lea_rip(RCX, M_KEY)
        a.call("__rt_abort")

    def _dict_contains(self):
        # RCX=dict, RDX=key -> RAX=0/1
        a = self.a
        a.label("__rt_dict_contains")
        self._prologue()
        a.call("__rt_dict_find_slot")
        a.mov_rr(RAX, R9)
        self._epilogue()

    def _dict_store(self):
        # RCX=dict, RDX=key, R8=val
        a = self.a
        a.label("__rt_dict_store")
        self._prologue()
        a.store(RCX, RBP, L1)                    # dict
        a.store(RDX, RBP, L2)                    # key
        a.store(R8, RBP, L3)                     # val
        a.load(R10, RBP, L1)                     # count*2 >= cap 则 grow
        a.load(R9, R10, DICT_COUNT)
        a.load(R11, R10, DICT_CAP)
        a.shift_imm("shl", R9, 1)
        a.alu_rr("cmp", R9, R11)
        a.jcc("jl", "__ds_go")
        a.load(RCX, RBP, L1)
        a.call("__rt_dict_grow")
        a.label("__ds_go")
        a.load(RCX, RBP, L1)
        a.load(RDX, RBP, L2)
        a.call("__rt_dict_find_slot")
        a.store(RAX, RBP, L4)
        a.test_rr(R9, R9)
        a.jcc("jne", "__ds_update")
        a.load(RAX, RBP, L4)                     # 新插入
        a.load(R11, RBP, L2)
        a.store(R11, RAX, SLOT_KEY)
        a.load(R11, RBP, L3)
        a.store(R11, RAX, SLOT_VAL)
        a.mov_imm32(R11, STATE_USED)
        a.store(R11, RAX, SLOT_STATE)
        a.load(R10, RBP, L1)                     # count++
        a.load(R11, R10, DICT_COUNT)
        a.alu_ri("add", R11, 1)
        a.store(R11, R10, DICT_COUNT)
        self._epilogue()
        a.label("__ds_update")
        a.load(RAX, RBP, L4)
        a.load(R11, RBP, L3)
        a.store(R11, RAX, SLOT_VAL)
        self._epilogue()

    def _dict_grow(self):
        # RCX=dict：容量翻倍并 rehash（墓碑不复制）
        a = self.a
        a.label("__rt_dict_grow")
        self._prologue()
        a.store(RCX, RBP, L1)                    # dict
        a.load(R10, RBP, L1)
        a.load(R11, R10, DICT_CAP)
        a.store(R11, RBP, L2)                    # old cap
        a.load(R11, R10, DICT_SLOTS)
        a.store(R11, RBP, L3)                    # old slots
        a.load(R10, RBP, L2)
        a.shift_imm("shl", R10, 1)
        a.store(R10, RBP, L4)                    # new cap
        a.mov_rr(RCX, R10)
        a.mov_imm32(R11, SLOT_BYTES)
        a.imul_rr(RCX, R11)
        a.mov_imm32(RDX, TAG_RAW)
        a.call("__rt_gc_alloc")
        a.store(RAX, RBP, L5)                    # new slots
        a.mov_rr(RDI, RAX)                       # 清零 new slots
        a.xor_rr(RAX, RAX)
        a.load(RCX, RBP, L4)
        a.mov_imm32(R11, 3)
        a.imul_rr(RCX, R11)
        a.rep_stosq()
        a.load(R10, RBP, L1)                     # dict 指向新表
        a.load(R11, RBP, L4)
        a.store(R11, R10, DICT_CAP)
        a.load(R11, RBP, L5)
        a.store(R11, R10, DICT_SLOTS)
        a.xor_rr(R11, R11)
        a.store(R11, RBP, L6)                    # i = 0
        a.label("__gw_l")
        a.load(R11, RBP, L6)
        a.load(R10, RBP, L2)
        a.alu_rr("cmp", R11, R10)
        a.jcc("jge", "__gw_done")
        a.load(R10, RBP, L3)                     # 旧槽基址
        a.load(R11, RBP, L6)
        a.mov_imm32(R9, SLOT_BYTES)
        a.imul_rr(R11, R9)
        a.alu_rr("add", R10, R11)
        a.load(R9, R10, SLOT_STATE)
        a.alu_ri("cmp", R9, STATE_USED)
        a.jcc("jne", "__gw_next")
        a.load(R8, R10, SLOT_KEY)
        a.load(R11, R10, SLOT_VAL)
        a.store(R11, RBP, L7)
        a.store(R8, RBP, L8)                    # 保存 key（find_slot 会破坏 R8）
        a.load(RCX, RBP, L1)                     # 新表找空槽
        a.load(RDX, RBP, L8)
        a.call("__rt_dict_find_slot")
        a.load(R8, RBP, L8)                     # 重新加载 key
        a.store(R8, RAX, SLOT_KEY)
        a.load(R11, RBP, L7)
        a.store(R11, RAX, SLOT_VAL)
        a.mov_imm32(R10, STATE_USED)
        a.store(R10, RAX, SLOT_STATE)
        a.label("__gw_next")
        a.load(R11, RBP, L6)
        a.alu_ri("add", R11, 1)
        a.store(R11, RBP, L6)
        a.jmp("__gw_l")
        a.label("__gw_done")
        self._epilogue()

    def _dict_len(self):
        # RCX=dict -> RAX=count
        a = self.a
        a.label("__rt_dict_len")
        self._prologue()
        a.load(RAX, RCX, DICT_COUNT)
        self._epilogue()
