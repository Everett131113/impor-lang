# -*- coding: utf-8 -*-
"""Linux x86-64 系统调用原语（零外部工具链）。

为 ELF64 后端提供与 Windows IAT 平行的平台原语，全部以直接 ``syscall`` 内联发射，
不经过 libc 或动态链接器。各 helper 是可嵌入函数帧的内联片段，调用方须把需要
保留的值放在局部栈槽或 callee-saved 寄存器中（与 Windows 版 call_rip 的破坏范围
一致：RAX/RCX/RDX/RSI/RDI/R8/R9/R10/R11 均可被改写）。

x86-64 Linux 调用约定：syscall 号在 RAX，参数依次 RDI/RSI/RDX/R10/R8/R9，
返回值在 RAX（错误时为 -errno）。
"""
from .x64asm import REG

RAX = REG["rax"]
RCX = REG["rcx"]
RDX = REG["rdx"]
RDI = REG["rdi"]
RSI = REG["rsi"]
R8 = REG["r8"]
R9 = REG["r9"]
R10 = REG["r10"]

# syscall 号
SYS_READ = 0
SYS_WRITE = 1
SYS_MMAP = 9
SYS_EXIT = 60
SYS_EXIT_GROUP = 233

# mmap 保护与标志
PROT_READ = 1
PROT_WRITE = 2
MAP_PRIVATE = 2
MAP_ANONYMOUS = 0x20
MAP_FAILED = -1


def emit_exit(a, code):
    """exit_group(code)，不返回。code 为立即数或寄存器号。"""
    a.mov_imm32(RAX, SYS_EXIT_GROUP)
    if isinstance(code, int) and code in range(16):
        # 低编号会被误判为寄存器，统一走立即数路径由调用方区分；这里只接受寄存器
        raise ValueError("请传入寄存器号或使用 emit_exit_imm")
    a.mov_rr(RDI, code)
    a.syscall()


def emit_exit_imm(a, code):
    """以立即数退出。"""
    a.mov_imm32(RAX, SYS_EXIT_GROUP)
    a.mov_imm32(RDI, code & 0xFFFFFFFF)
    a.syscall()


def emit_write(a, fd_imm, buf_reg, len_reg):
    """write(fd, buf, len)。破坏 RAX/RDI/RSI/RDX；返回写入字节数于 RAX。"""
    a.mov_imm32(RAX, SYS_WRITE)
    a.mov_imm32(RDI, fd_imm)
    a.mov_rr(RSI, buf_reg)
    a.mov_rr(RDX, len_reg)
    a.syscall()


def emit_anon_mmap(a, size_reg, prot_imm):
    """匿名私有 mmap，size 在 size_reg，返回可写/可读地址于 RAX。

    破坏 RAX/RDI/RSI/RDX/R10/R8/R9。prot_imm 为 PROT_* 组合。
    """
    a.mov_imm32(RAX, SYS_MMAP)
    a.xor_rr(RDI, RDI)                       # addr = NULL，内核选择
    a.mov_rr(RSI, size_reg)                  # length
    a.mov_imm32(RDX, prot_imm)               # prot
    a.mov_imm64(R10, MAP_PRIVATE | MAP_ANONYMOUS)
    a.mov_imm64(R8, 0xFFFFFFFFFFFFFFFF)      # fd = -1
    a.xor_rr(R9, R9)                         # offset = 0
    a.syscall()
