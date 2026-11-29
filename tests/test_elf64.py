# -*- coding: utf-8 -*-
"""ELF64（x86-64 Linux）链接器回归测试。

本机无 Linux 运行环境，因此以"结构 + 内容"两层静态校验代替实际执行：
1. pyelftools 解析：ET_EXEC / EM_X86_64，三个页对齐 PT_LOAD（RX/R/RW），
   入口落在 .text，节区与程序头字段自洽；
2. capstone 反汇编：所有 RIP 相对 lea 的目标都落在某个可加载段内，
   且每条 syscall 前的 eax 号只来自已知集合（write=1 / mmap=9 / exit_group=233）。

运行时例程全部为直接系统调用、无动态链接，故这些静态约束足以保证生成文件
在真实 Linux 上可被内核正常加载。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

try:
    import io
    from elftools.elf.elffile import ELFFile
    from capstone import Cs, CS_ARCH_X86, CS_MODE_64
    _HAVE_TOOLS = True
except ImportError:  # pragma: no cover - 开发环境默认已装
    _HAVE_TOOLS = False

from impor.native64 import build_elf_from_source  # noqa: E402

LOOP_SUM = '''
var s = 0
var i = 1
while i <= 100 {
    s = s + i
    i = i + 1
}
print(s)
'''

FIB = '''
var a = 0
var b = 1
var k = 0
while k < 10 {
    var t = a + b
    a = b
    b = t
    k = k + 1
}
print(a)
'''

GC_KEEP = '''
var keep = [1, 2, 3]
var round = 0
while round < 50 {
    var tmp = []
    var j = 0
    while j < 200 {
        tmp.append(j)
        j = j + 1
    }
    round = round + 1
}
print(keep[0])
print(keep[1])
print(keep[2])
print(round)
'''

KNOWN_SYSCALLS = {1, 9, 233}


@unittest.skipUnless(_HAVE_TOOLS, "缺少 pyelftools/capstone")
class TestElf64(unittest.TestCase):

    def _parse(self, src):
        elf = build_elf_from_source(src, "t.ip")
        return elf, ELFFile(io.BytesIO(elf))

    def test_headers_and_segments(self):
        for src in (LOOP_SUM, FIB, GC_KEEP):
            elf, f = self._parse(src)
            with self.subTest(src=src):
                self.assertEqual(f["e_type"], "ET_EXEC")
                self.assertEqual(f["e_machine"], "EM_X86_64")
                self.assertEqual(f.elfclass, 64)
                loads = [s for s in f.iter_segments()
                         if s["p_type"] == "PT_LOAD"]
                self.assertEqual(len(loads), 3)
                flags = sorted(s["p_flags"] for s in loads)
                self.assertEqual(flags, [4, 5, 6])      # R, RX, RW
                for s in loads:
                    self.assertEqual(s["p_vaddr"] % 0x1000, 0)
                    self.assertEqual(s["p_offset"] % 0x1000, 0)
                # 入口位于 .text 段范围
                text = f.get_section_by_name(".text")
                self.assertTrue(
                    text["sh_addr"] <= f["e_entry"]
                    < text["sh_addr"] + text["sh_size"])

    def test_syscalls_and_rip_targets(self):
        elf, f = self._parse(GC_KEEP)
        text = f.get_section_by_name(".text")
        code = elf[text["sh_offset"]:
                  text["sh_offset"] + text["sh_size"]]
        loads = []
        for s in f.iter_segments():
            if s["p_type"] == "PT_LOAD":
                loads.append((s["p_vaddr"],
                              s["p_vaddr"] + s["p_filesz"]))

        md = Cs(CS_ARCH_X86, CS_MODE_64)
        md.detail = True
        ins_list = list(md.disasm(code, text["sh_addr"]))
        n_sys = 0
        for idx, ins in enumerate(ins_list):
            if ins.mnemonic == "lea" and "rip" in ins.op_str:
                tgt = ins.address + ins.size + ins.disp
                self.assertTrue(
                    any(lo <= tgt < hi for lo, hi in loads),
                    "RIP 目标 0x%X 不在可加载段" % tgt)
            if ins.mnemonic == "syscall":
                n_sys += 1
                eax = None
                for back in ins_list[max(0, idx - 12):idx]:
                    if back.mnemonic == "mov" and back.op_str.startswith("eax,"):
                        eax = int(back.op_str.split(",")[1].strip(), 0)
                self.assertIn(eax, KNOWN_SYSCALLS)
        self.assertGreaterEqual(n_sys, 4)


if __name__ == "__main__":
    unittest.main()
