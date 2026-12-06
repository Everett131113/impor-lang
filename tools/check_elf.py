# -*- coding: utf-8 -*-
"""check_elf.py — ELF64 产物结构验收（S0 门槛）

不依赖 readelf / objdump，纯 Python 解析，Windows 上也能跑。
用法：
    python tools/check_elf.py tests/sys/s0_sum.elf
    python tools/check_elf.py tests/sys/*.elf --quiet

判据（任一不满足即 exit 1）：
  1. e_ident 魔数 7f 45 4c 46，"ELF"
  2. EI_CLASS = 2（64 位）
  3. EI_DATA = 1（小端）
  4. e_type = 2（ET_EXEC，非 PIE，可直接 execve）
  5. e_machine = 62（EM_X86_64）
  6. 程序头里**没有** PT_INTERP（否则依赖动态链接器）
  7. 程序头里**没有** PT_DYNAMIC（否则依赖 .dynamic / 重定位）
  8. e_entry 落在某个可执行 PT_LOAD 段内
  9. 至少一个可写 PT_LOAD（堆/全局数据需要）
"""
import struct
import sys

PT_LOAD = 1
PT_DYNAMIC = 2
PT_INTERP = 3
PF_X = 1
PF_W = 2


def check(path):
    with open(path, "rb") as f:
        blob = f.read()
    bad = []
    if len(blob) < 64:
        return ["文件小于一个 ELF 头"]
    if blob[:4] != b"\x7fELF":
        bad.append("魔数不是 7f 45 4c 46")
    ei_class, ei_data = blob[4], blob[5]
    if ei_class != 2:
        bad.append("EI_CLASS=%d，不是 64 位" % ei_class)
    if ei_data != 1:
        bad.append("EI_DATA=%d，不是小端" % ei_data)

    (e_type, e_machine, _ver, e_entry, e_phoff, _shoff, _flags,
     _ehsize, e_phentsize, e_phnum) = struct.unpack_from("<HHIQQQIHHH", blob, 16)

    if e_type != 2:
        bad.append("e_type=%d，不是 ET_EXEC" % e_type)
    if e_machine != 62:
        bad.append("e_machine=%d，不是 EM_X86_64(62)" % e_machine)

    phs = []
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        p_type, p_flags, p_offset, p_vaddr, _paddr, p_filesz, p_memsz, _al = \
            struct.unpack_from("<IIQQQQQQ", blob, off)
        phs.append((p_type, p_flags, p_offset, p_vaddr, p_filesz, p_memsz))

    types = [p[0] for p in phs]
    if PT_INTERP in types:
        bad.append("存在 PT_INTERP（依赖动态链接器）")
    if PT_DYNAMIC in types:
        bad.append("存在 PT_DYNAMIC（依赖重定位/动态符号）")

    loads = [p for p in phs if p[0] == PT_LOAD]
    if not loads:
        bad.append("没有 PT_LOAD 段")
    entry_ok = False
    for _t, _fl, _off, vaddr, filesz, memsz in loads:
        if vaddr <= e_entry < vaddr + max(filesz, memsz):
            entry_ok = True
            break
    if not entry_ok:
        bad.append("e_entry=0x%x 不在任何 PT_LOAD 段内" % e_entry)
    if not any(p[1] & PF_X for p in loads):
        bad.append("没有可执行 PT_LOAD 段")
    if not any(p[1] & PF_W for p in loads):
        bad.append("没有可写 PT_LOAD 段")

    stats = {
        "path": path,
        "size": len(blob),
        "entry": e_entry,
        "phnum": e_phnum,
        "loads": len(loads),
        "segments": ["LOAD" if p[0] == PT_LOAD else "T%d" % p[0] for p in phs],
    }
    return bad, stats


def main(argv):
    quiet = "--quiet" in argv
    paths = [a for a in argv[1:] if not a.startswith("--")]
    if not paths:
        print("用法: python tools/check_elf.py FILE.elf [FILE.elf ...] [--quiet]")
        return 2
    fail = 0
    for p in paths:
        bad, stats = check(p)
        if bad:
            fail += 1
            print("FAIL %s" % p)
            for b in bad:
                print("  - %s" % b)
        elif not quiet:
            print("OK   %s  %d 字节  entry=0x%x  段=%s"
                  % (p, stats["size"], stats["entry"], ",".join(stats["segments"])))
    if not quiet:
        print("%d 个文件，%d 个通过，%d 个失败" % (len(paths), len(paths) - fail, fail))
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))