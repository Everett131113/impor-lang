# -*- coding: utf-8 -*-
"""run_elf_tests.py — S0 门禁：ELF64 产物在真 Linux 上跑对

用法（必须在 Linux / x86-64 上执行）：
    python tests/sys/run_elf_tests.py
    python tests/sys/run_elf_tests.py --keep      # 保留产物便于 gdb/objdump

约定（每个用例三个文件，后两个可选）：
    NAME.impor   源文件
    NAME.expect  期望 stdout（缺失 = 期望空输出）
    NAME.exit    期望退出码（缺失 = 0）
    NAME.fail    负用例：**必须构建失败**，文件内容是要出现在错误里的子串（可空）

判据（全部满足才算过）：
    1. `impor native build NAME.impor --elf` 成功
    2. tools/check_elf.py 结构验收通过（无 PT_INTERP / 无 PT_DYNAMIC）
    3. 真正执行产物，stdout 与 .expect 逐字节相同
    4. 退出码等于 .exit（默认 0）

为什么必须真跑：v5.17.2 之前 ELF 只验证过"能生成"，从未在 Linux 上执行。
S0 首次真跑就暴露两个致命缺陷（未解析的 VirtualAlloc / exit_group 号写成 233）。
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
PY = sys.executable


def collect():
    names = sorted(f[:-6] for f in os.listdir(HERE) if f.endswith(".impor"))
    return [n for n in names if not n.startswith("_")]


def read_opt(path, default):
    if not os.path.isfile(path):
        return default
    with open(path, "rb") as f:
        return f.read()


def one(name, outdir, keep):
    src = os.path.join(HERE, name + ".impor")
    elf = os.path.join(outdir, name + ".elf")
    fail_path = os.path.join(HERE, name + ".fail")
    want_out = read_opt(os.path.join(HERE, name + ".expect"), b"")
    raw_exit = read_opt(os.path.join(HERE, name + ".exit"), b"0").strip()
    want_rc = int(raw_exit or b"0")

    args = [PY, os.path.join(ROOT, "Impor.py"), "native", "build", src,
            "--elf", "-o", elf]
    is_fs = os.path.isfile(os.path.join(HERE, name + ".fs"))
    if is_fs:
        # 裸机档用例：换 --freestanding，并要求产物真的够小
        args = [PY, os.path.join(ROOT, "Impor.py"), "native", "build", src,
                "--freestanding", "-o", elf]
    # NAME.base：指定映像基址（加载器要把 0x400000 让给被加载的程序）
    base_path = os.path.join(HERE, name + ".base")
    if os.path.isfile(base_path):
        args[-2:-2] = ["--base",
                       read_opt(base_path, b"").decode("utf-8").strip()]
    r = subprocess.run(args, capture_output=True, text=True)

    # 负用例：必须构建失败，且错误里出现指定子串
    if os.path.isfile(fail_path):
        want = read_opt(fail_path, b"").decode("utf-8", "replace").strip()
        if r.returncode == 0:
            return False, "负用例却构建成功了（应当拒绝）"
        if want and want not in (r.stdout + r.stderr):
            return False, "错误信息里没有出现 %r" % want
        return True, "按预期拒绝（%s）" % want

    if r.returncode != 0 or not os.path.isfile(elf):
        return False, "构建失败 rc=%d\n%s%s" % (r.returncode, r.stdout, r.stderr)

    c = subprocess.run([PY, os.path.join(ROOT, "tools", "check_elf.py"), elf],
                       capture_output=True, text=True)
    if c.returncode != 0:
        return False, "结构验收失败\n" + c.stdout + c.stderr

    if is_fs:
        # 体积门槛只看文件字节：紧凑布局后不该再有页填充藏着掖着
        size = os.path.getsize(elf)
        if size >= 8192:
            return False, "裸机档产物 %d 字节，没有压进 8 KB" % size

    os.chmod(elf, 0o755)
    # NAME.args：按空白切分后作为命令行参数传给产物（用于验证 argv 解析）
    argv_extra = []
    # NAME.loads：先构建列出的用例，把它们的产品路径作为参数传进去。
    # 给加载器用：被加载的子程序必须已经是一个真的 ELF，而不是写死的路径。
    loads_path = os.path.join(HERE, name + ".loads")
    if os.path.isfile(loads_path):
        for child in read_opt(loads_path, b"").decode("utf-8").split():
            csrc = os.path.join(HERE, child + ".impor")
            celf = os.path.join(outdir, child + ".elf")
            cargs = [PY, os.path.join(ROOT, "Impor.py"), "native", "build",
                     csrc, "--elf", "-o", celf]
            if os.path.isfile(os.path.join(HERE, child + ".fs")):
                # 被加载者自己也要是裸机档时才认它自己的 argv（os_argc/os_argv
                # 只有裸机档 _start 才会填）
                cargs = [PY, os.path.join(ROOT, "Impor.py"), "native", "build",
                         csrc, "--freestanding", "-o", celf]
            if os.path.isfile(os.path.join(HERE, child + ".base")):
                cargs[-2:-2] = ["--base", read_opt(
                    os.path.join(HERE, child + ".base"), b"").decode().strip()]
            cb = subprocess.run(cargs, capture_output=True, text=True)
            if cb.returncode != 0 or not os.path.isfile(celf):
                return False, "被加载用例 %s 构建失败\n%s%s" % (
                    child, cb.stdout, cb.stderr)
            os.chmod(celf, 0o755)
            argv_extra.append(celf)
    args_path = os.path.join(HERE, name + ".args")
    if os.path.isfile(args_path):
        argv_extra += read_opt(args_path, b"").decode("utf-8").split()
    e = subprocess.run([elf] + argv_extra, capture_output=True, cwd=outdir)
    if e.returncode != want_rc:
        return False, "退出码 %d != 期望 %d（stdout=%r）" % (
            e.returncode, want_rc, e.stdout)
    if e.stdout != want_out:
        return False, "stdout 不符\n  实际=%r\n  期望=%r" % (e.stdout, want_out)
    if os.path.isfile(os.path.join(HERE, name + ".stderr")):
        # 预期报错用例：stderr 必须逐字节等于 .stderr 内容
        want_err = read_opt(os.path.join(HERE, name + ".stderr"), b"")
        if e.stderr != want_err:
            return False, "stderr 不符\n  实际=%r\n  期望=%r" % (e.stderr, want_err)
    elif e.stderr:
        return False, "stderr 非空：%r" % e.stderr
    if not keep:
        os.remove(elf)
    return True, "%d 字节" % os.path.getsize(elf) if keep else "ok"


def main(argv):
    keep = "--keep" in argv
    if not sys.platform.startswith("linux"):
        print("跳过：本脚本只在 Linux/x86-64 上有效（当前 %s）" % sys.platform)
        return 0
    outdir = tempfile.mkdtemp(prefix="elf_s0_")
    names = collect()
    if not names:
        print("没有用例：tests/sys/*.impor")
        return 1
    fail = 0
    for n in names:
        ok, msg = one(n, outdir, keep)
        print(("PASS %-12s %s" % (n, msg)) if ok else ("FAIL %-12s %s" % (n, msg)))
        if not ok:
            fail += 1
    print("%d 个用例，%d 通过，%d 失败（产物目录 %s）"
          % (len(names), len(names) - fail, fail, outdir))
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))