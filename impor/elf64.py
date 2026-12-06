# -*- coding: utf-8 -*-
"""Impor 自有的 ELF64 链接器（零外部工具链，目标 x86-64 Linux）。

把 x64asm 编出的机器码、只读字符串与可写全局数据组装成一个静态、可直接运行的
64 位 ELF（ET_EXEC，EM_X86_64）：自己构造 ELF 头、程序头（PT_LOAD）与节区头，
自己回填数据符号的 RIP 相对引用。不依赖动态链接器、libc 或重定位表——运行时
例程（write/exit/mmap）全部由直接 Linux 系统调用实现，因此无需 PLT/GOT。

仅覆盖 Impor 本后端所需；与 pe64 共享同一套 RIP 相对寻址约定。
"""
import struct

LOAD_BASE = 0x00400000
PAGE = 0x1000

# 各段虚拟地址（== 文件偏移 + LOAD_BASE，即 vaddr - LOAD_BASE == file offset）
TEXT_VADDR = LOAD_BASE + PAGE          # 0x401000，文件偏移 0x1000
RODATA_VADDR = LOAD_BASE + 2 * PAGE    # 0x402000
DATA_VADDR = LOAD_BASE + 3 * PAGE      # 0x403000

# e_type / e_machine
ET_EXEC = 2
EM_X86_64 = 0x3E

# 程序头类型与标志
PT_LOAD = 1
PF_X = 1
PF_W = 2
PF_R = 4

# 节区类型与标志
SHT_NULL = 0
SHT_PROGBITS = 1
SHT_STRTAB = 3
SHF_WRITE = 1
SHF_ALLOC = 2
SHF_EXECINSTR = 4


def _align(v, n):
    return (v + n - 1) & ~(n - 1)


class _Blob:
    """紧凑累积字节，按对齐分配并记录符号在 blob 内的偏移。"""

    def __init__(self):
        self.buf = bytearray()
        self.off = {}

    def align(self, n):
        while len(self.buf) % n:
            self.buf.append(0)

    def add(self, content, sym=None):
        if sym is not None:
            self.off[sym] = len(self.buf)
        self.buf += bytes(content)


def _elf_header(entry_vaddr, phoff, phnum, shoff, shnum, shstrndx):
    e_ident = bytearray(16)
    e_ident[0:4] = b"\x7fELF"
    e_ident[4] = 2            # EI_CLASS = ELFCLASS64
    e_ident[5] = 1            # EI_DATA = ELFDATA2LSB
    e_ident[6] = 1            # EI_VERSION = EV_CURRENT
    e_ident[7] = 0            # EI_OSABI = System V
    h = bytearray(e_ident)
    h += struct.pack(
        "<HHIQQQIHHHHHH",
        ET_EXEC,               # e_type
        EM_X86_64,             # e_machine
        1,                     # e_version
        entry_vaddr,           # e_entry
        phoff,                 # e_phoff
        shoff,                 # e_shoff
        0,                     # e_flags
        64,                    # e_ehsize
        56,                    # e_phentsize
        phnum,                 # e_phnum
        64,                    # e_shentsize
        shnum,                 # e_shnum
        shstrndx,              # e_shstrndx
    )
    assert len(h) == 64, len(h)
    return bytes(h)


def _phdr(ptype, flags, offset, vaddr, filesz, memsz, align=PAGE):
    return struct.pack(
        "<IIQQQQQQ",
        ptype, flags, offset, vaddr, vaddr, filesz, memsz, align)


def _phdr32(ptype, flags, offset, vaddr, filesz, memsz, align=PAGE):
    """ELFCLASS32 程序头（32 字节）。地址字段都是 32 位。"""
    return struct.pack(
        "<IIIIIIII",
        ptype, offset, vaddr, vaddr, filesz, memsz, flags, align)


def _shdr(name, stype, flags, addr, offset, size, link=0, info=0,
          addralign=1, entsize=0):
    return struct.pack(
        "<IIQQQQIIQQ",
        name, stype, flags, addr, offset, size, link, info,
        addralign, entsize)


def link_elf(asm, rodata, data, entry_symbol, compact=False, base=LOAD_BASE):
    """组装静态 ELF64 字节。

    asm: 已构造好的 x64asm.Asm（无需先 finish，本函数统一处理）
    rodata: {符号: bytes} 只读数据（字符串等），映射到 RODATA 段
    data: {符号: bytes} 可写全局数据，映射到 DATA 段
    entry_symbol: 入口标签（asm 内）
    compact: 紧凑布局。默认三段按 0x1000 对齐、权限分离（text=R+X、rodata=R、
        data=R+W），代价是每个段各自补齐页大小，小程序的填充远大于内容。
        compact=True 时改成单个 R+W+X 的 PT_LOAD、内容首尾相接只做 8/16 字节
        对齐，体积按"内容字节"走。用于裸机档：那里没有 W^X 需求，只有体积。
    base: 映像基址，默认 LOAD_BASE（0x400000，Linux 的常规 ET_EXEC 位置）。
        存在的理由是 5.20.0 的 ELF 加载器：加载器自身与它要加载的子程序
        若同在 0x400000，铺段时会把正在执行自己的代码覆盖掉。产物全部是
        RIP 相对寻址，换基址不需要重定位表，只改这里算出的 vaddr。
    """
    if base % PAGE:
        raise ValueError("映像基址必须页对齐（0x%x 不是 0x%x 的倍数）"
                         % (base, PAGE))
    if base < PAGE:
        raise ValueError("映像基址过小：0x%x" % base)
    # 1) 解析内部标签，得到含外部占位（仍为0）的代码
    code = bytearray(asm.finish())

    # 2) 构建只读/可写 blob
    rb = _Blob()
    rb.align(8)
    for sym, content in rodata.items():
        rb.align(8)
        rb.add(content, sym)
    db = _Blob()
    db.align(8)
    for sym, content in data.items():
        db.align(8)
        db.add(content, sym)

    # 3) 动态段布局：文件偏移连续且页对齐，虚拟地址保持 vaddr-LOAD_BASE==foff
    if compact:
        # 单段紧凑布局：ELF 头 + 1 个程序头 → .text（16 对齐）→ .rodata（8 对齐）
        # → .data（8 对齐），全部落在同一个 RWX 段内，没有页填充。
        text_foff = _align(64 + 56, 16)
        text_file = len(code)
        rodata_foff = _align(text_foff + text_file, 8)
        ro_file = len(rb.buf)
        data_foff = _align(rodata_foff + ro_file, 8)
        data_file = len(db.buf)
    else:
        text_foff = PAGE
        text_file = _align(len(code), PAGE)
        rodata_foff = text_foff + text_file
        ro_file = _align(len(rb.buf), PAGE)
        data_foff = rodata_foff + ro_file
        data_file = _align(len(db.buf), PAGE)

    text_vaddr = base + text_foff
    rodata_vaddr = base + rodata_foff
    data_vaddr = base + data_foff

    symbol_vaddr = {}
    for sym, off in rb.off.items():
        symbol_vaddr[sym] = rodata_vaddr + off
    for sym, off in db.off.items():
        symbol_vaddr[sym] = data_vaddr + off

    # 4) 回填数据符号的 RIP 相对引用（无 IAT，全部为段内数据符号）
    for at, target, length, start in asm.extern_fixups():
        if target not in symbol_vaddr:
            raise ValueError("ELF 链接期未解析符号: %s" % target)
        disp = symbol_vaddr[target] - (text_vaddr + at + length)
        struct.pack_into("<i", code, at, disp)

    if entry_symbol not in asm.labels:
        raise ValueError("入口符号未定义: %s" % entry_symbol)
    entry_vaddr = text_vaddr + asm.labels[entry_symbol]

    # 5) 程序头。默认 3 个 PT_LOAD（第一个从文件 0 起，覆盖 ELF/程序头与 .text）；
    #    紧凑模式 1 个 RWX 段覆盖全部内容——没有页填充，也就没有 W^X。
    if compact:
        phnum = 1
        phoff = 64
        whole = data_foff + data_file
        phdrs = _phdr(PT_LOAD, PF_R | PF_X | PF_W, 0, base, whole, whole)
    else:
        phnum = 3
        phoff = 64
        text_load_memsz = text_foff + text_file
        phdrs = b"".join((
            _phdr(PT_LOAD, PF_R | PF_X, 0, base,
                  text_load_memsz, text_load_memsz),
            _phdr(PT_LOAD, PF_R, rodata_foff, rodata_vaddr, ro_file, ro_file),
            _phdr(PT_LOAD, PF_R | PF_W, data_foff, data_vaddr,
                  data_file, data_file),
        ))

    # 6) 节区名表与节区头（仅供工具识别，不被加载）
    shstr = _Blob()
    shstr.add(b"\0")                      # 索引 0：空串
    sec_names = (".text", ".rodata", ".data", ".shstrtab")
    name_idx = {}
    for nm in sec_names:
        name_idx[nm] = len(shstr.buf)
        shstr.add(nm.encode("ascii") + b"\0")

    shstrtab_foff = data_foff + data_file
    shoff = _align(shstrtab_foff + len(shstr.buf), 8)
    shdrs = b"".join((
        _shdr(0, SHT_NULL, 0, 0, 0, 0),
        _shdr(name_idx[".text"], SHT_PROGBITS,
              SHF_ALLOC | SHF_EXECINSTR, text_vaddr, text_foff, len(code),
              addralign=16),
        _shdr(name_idx[".rodata"], SHT_PROGBITS,
              SHF_ALLOC, rodata_vaddr, rodata_foff, len(rb.buf), addralign=8),
        _shdr(name_idx[".data"], SHT_PROGBITS,
              SHF_ALLOC | SHF_WRITE, data_vaddr, data_foff, len(db.buf),
              addralign=8),
        _shdr(name_idx[".shstrtab"], SHT_STRTAB, 0, 0,
              shstrtab_foff, len(shstr.buf), addralign=1),
    ))
    shnum = 5
    shstrndx = 4

    # 7) 组装文件（各段偏移连续，顺序追加）
    out = bytearray()
    out += _elf_header(entry_vaddr, phoff, phnum, shoff, shnum, shstrndx)
    out += phdrs
    out += bytes(text_foff - len(out))              # 填充到 .text
    out += bytes(code)
    out += bytes(rodata_foff - len(out))            # 到 .rodata（紧凑时只有对齐缝）
    out += bytes(rb.buf)
    out += bytes(data_foff - len(out))              # 到 .data
    out += bytes(db.buf)
    out += bytes(shstrtab_foff - len(out))
    out += bytes(shstr.buf)
    out += bytes(shoff - len(out))                  # 对齐到节区头
    out += shdrs
    return bytes(out)



def link_elf32_kernel(asm, rodata, data, entry_symbol, base=0x100000):
    """输出 **ELFCLASS32 容器**，里面装的仍是 x86-64 代码。

    为什么非要是 32 位容器：Multiboot v1 规定映像头是 i386 ELF，QEMU 的
    `-kernel` 也照此实现（`load_elf32`）——丢给它 ELFCLASS64 会直接拒绝：
    "Cannot load x86-64 image, give a 32bit one"。容器是给加载器看的，
    机器码是什么意思由我们自己切换长模式决定，两者不冲突。

    布局与三段非紧凑布局一致（text 固定在 base+0x1000），因为 32 位入口里
    的 GDT 指针、远跳目标都是按"文本段落在 base+0x1000"算出来的绝对地址。
    不写节区头：内核不需要工具链去读它，少两百字节也少一处出错可能。
    """
    if base % PAGE:
        raise ValueError("映像基址必须页对齐")
    code = bytearray(asm.finish())

    rb = _Blob()
    rb.align(8)
    for sym, content in rodata.items():
        rb.align(8)
        rb.add(content, sym)
    db = _Blob()
    db.align(8)
    for sym, content in data.items():
        db.align(8)
        db.add(content, sym)

    text_foff = PAGE
    text_file = _align(len(code), PAGE)
    rodata_foff = text_foff + text_file
    ro_file = _align(len(rb.buf), PAGE)
    data_foff = rodata_foff + ro_file
    data_file = _align(len(db.buf), PAGE)

    text_vaddr = base + text_foff
    rodata_vaddr = base + rodata_foff
    data_vaddr = base + data_foff

    symbol_vaddr = {}
    for sym, off in rb.off.items():
        symbol_vaddr[sym] = rodata_vaddr + off
    for sym, off in db.off.items():
        symbol_vaddr[sym] = data_vaddr + off
    for at, target, length, start in asm.extern_fixups():
        if target not in symbol_vaddr:
            raise ValueError("ELF 链接期未解析符号: %s" % target)
        disp = symbol_vaddr[target] - (text_vaddr + at + length)
        struct.pack_into("<i", code, at, disp)

    if entry_symbol not in asm.labels:
        raise ValueError("入口符号未定义: %s" % entry_symbol)
    entry_vaddr = text_vaddr + asm.labels[entry_symbol]
    if entry_vaddr > 0xFFFFFFFF:
        raise ValueError("内核入口超出 32 位可寻址范围")

    phnum = 3
    phoff = 52
    text_memsz = text_foff + text_file
    # filesz 只算真实内容，memsz 才包含页内补齐——加载器按 memsz 清零，
    # 若 filesz 也写补齐后的大小，文件其实没有那么多字节，QEMU 会直接拒绝。
    phdrs = b"".join((
        _phdr32(PT_LOAD, PF_R | PF_X, 0, base, text_memsz, text_memsz),
        _phdr32(PT_LOAD, PF_R, rodata_foff, rodata_vaddr,
                len(rb.buf), ro_file),
        _phdr32(PT_LOAD, PF_R | PF_W, data_foff, data_vaddr,
                len(db.buf), data_file),
    ))

    ident = b"\x7fELF" + bytes((1, 1, 1, 0, 0)) + b"\0" * 7   # CLASS32 / LSB
    ehdr = struct.pack(
        "<16sHHIIIIIHHHHHH",
        ident, 2, 3, 1,                # ET_EXEC / EM_386 / EV_CURRENT
        entry_vaddr, phoff, 0, 0,
        52, 32, phnum, 0, 0, 0,
    )

    out = bytearray(ehdr)
    out += phdrs
    out += bytes(text_foff - len(out))
    out += bytes(code)
    out += bytes(rodata_foff - len(out))
    out += bytes(rb.buf)
    out += bytes(data_foff - len(out))
    out += bytes(db.buf)

    # 段表（5.34.0）：把三段边界刻进第 0 页 0xF00 处。
    # 内核起来时唯一能拿到的"自己长什么样"的证据就是这张表——Multiboot 只给
    # 模块表，不给内核自己的程序头。三段的边界必须**页对齐**：一段横跨页边界
    # 就没法用页权限表达（上面 text_file/ro_file/data_file 都 _align 到 PAGE，正是为此）。
    from .kern_rt import SEGTAB_OFF, SEGTAB_MAGIC
    table = struct.pack(
        "<7Q", SEGTAB_MAGIC,
        text_vaddr, text_vaddr + text_file,
        rodata_vaddr, rodata_vaddr + ro_file,
        data_vaddr, data_vaddr + data_file)
    end = SEGTAB_OFF + len(table)
    if end > text_foff:
        raise ValueError("段表放不下：%#x 越过 .text 起点 %#x" % (end, text_foff))
    out[SEGTAB_OFF:end] = table
    return bytes(out)
