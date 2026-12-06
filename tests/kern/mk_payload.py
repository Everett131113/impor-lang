#!/usr/bin/env python3
"""生成 k8 的内核载荷：一个最小的 ELF64 可执行文件。

只有一件事要注意：**程序头和代码之间不能有空洞**。p_offset 必须正好等于
代码在文件里的起点，filesz 必须正好等于代码长度。之前手写的那版把
p_offset 写成 0x78（= 64 字节 ehdr + 56 字节 phdr），而代码其实落在 0xF0，
中间 120 个字节是零；内核老老实实照着 p_offset 拷，拷进用户页的自然是零页，
于是入口 0x200000 上第一条指令就是 `00 00`，取指即 #PF。
"""
import struct
import sys

EHDR = 64
PHDR = 56
CODE_OFF = EHDR + PHDR
BASE = 0x200000


def build():
    # 用 int 0x80 打 "ELF!\n"，共五次 write(1, msg, ...)，最后 exit(0)。
    # 内核 syscall 表：rax=1 write(rdi=字符, rsi=忽略, rdx=忽略)；rax=60 exit(rdi=状态)
    code = bytearray()

    def mov_rax(v):
        code.extend(b"\x48\xC7\xC0" + struct.pack("<i", v))

    def mov_rdi(v):
        code.extend(b"\x48\xC7\xC7" + struct.pack("<i", v))

    for ch in b"ELF!\n":
        mov_rax(1)
        mov_rdi(ch)
        code.extend(b"\xCD\x80")
    mov_rax(60)
    mov_rdi(0)
    code.extend(b"\xCD\x80")
    code.extend(b"\xEB\xFE")  # 兜底 jmp $

    code = bytes(code)

    ehdr = struct.pack(
        "<4sBBBB8sHHIQQQIHHHHHH",
        b"\x7fELF", 2, 1, 1, 0, b"\x00" * 8,
        2, 0x3E, 1,          # e_type=EXEC, e_machine=x86-64, e_version=1
        BASE,                # e_entry
        EHDR,                # e_phoff
        0,                   # e_shoff
        0,                   # e_flags
        EHDR, PHDR, 1,       # e_ehsize, e_phentsize, e_phnum
        64, 0, 0,            # e_shentsize, e_shnum, e_shstrndx
    )
    assert len(ehdr) == EHDR, len(ehdr)

    ph = struct.pack(
        "<IIQQQQQQ",
        1,                   # p_type = PT_LOAD
        5,                   # p_flags = R|X
        CODE_OFF,            # p_offset：就是代码的真实偏移
        BASE,                # p_vaddr
        BASE,                # p_paddr
        len(code),           # p_filesz
        len(code),           # p_memsz
        0x1000,
    )
    assert len(ph) == PHDR, len(ph)

    blob = ehdr + ph + code
    assert len(blob) == CODE_OFF + len(code)
    return blob


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "k8_elf.payload"
    blob = build()
    with open(out, "wb") as f:
        f.write(blob)
    print(f"{out}: {len(blob)} 字节，entry=0x{BASE:X}，code@{CODE_OFF}(0x{CODE_OFF:X})")