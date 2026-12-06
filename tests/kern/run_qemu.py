# -*- coding: utf-8 -*-
"""裸机内核门禁：构建 `--kernel` 产物，丢进 QEMU 跑，断言串口输出与退出码。

为什么单独一套门禁：`tests/sys` 里的用例全是 Linux 用户态 ELF（走 syscall）。
内核档根本不经过 execve，只能靠 `qemu-system-x86_64 -kernel` 才验得到，
而它需要 QEMU 与 32 位 Multiboot 容器——和用户态链路完全两套。

用法：
    python tests/kern/run_qemu.py            # 跑全部
    python tests/kern/run_qemu.py k0 k1      # 按名字过滤
    python tests/kern/run_qemu.py --keep     # 保留产物

约定（与 tests/sys 对齐）：
    X.impor  +  X.expect（逐行须出现，按顺序）  +  X.exit（isa-debug-exit 的写入值）
退出码由 QEMU 的 isa-debug-exit 设备给：写 v → 进程退出码 (v<<1)|1。
"""
import os
import subprocess
import sys
import glob

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
OUT = os.path.join(ROOT, "build", "kern")

QEMU = "qemu-system-x86_64"
QEMU_ARGS = [
    "-display", "none", "-serial", "stdio", "-m", "128",
    "-no-reboot", "-device", "isa-debug-exit,iobase=0xf4,iosize=0x04",
]


def build(src, out):
    cmd = [sys.executable, os.path.join(ROOT, "Impor.py"), "native", "build",
           src, "--kernel", "-o", out]
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        return None, (r.stdout + r.stderr).strip()
    return out, None


def run_qemu(elf, timeout=20, initrd=None):
    extra = ["-initrd", initrd] if initrd else []
    try:
        r = subprocess.run([QEMU, "-kernel", elf] + extra + QEMU_ARGS,
                           capture_output=True, text=True, timeout=timeout)
        return r.stdout, r.returncode, None
    except subprocess.TimeoutExpired as e:
        return (e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or ""), None, "超时"
    except FileNotFoundError:
        return "", None, "找不到 qemu-system-x86_64"


def read_text(path, default=""):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def check_one(src, keep):
    name = os.path.splitext(os.path.basename(src))[0]
    base = os.path.splitext(src)[0]
    elf = os.path.join(OUT, name + ".elf")
    built, err = build(src, elf)
    if built is None:
        return name, False, "构建失败：\n" + err
    # 用例旁边放一个 X.payload 就当成 Multiboot 模块传给 QEMU（-initrd），
    # 这样"内核加载一个真的 ELF"才是真的从外部拿到文件，而不是源码里塞字节数组。
    payload = base + ".payload"
    out, rc, qerr = run_qemu(elf, initrd=payload if os.path.exists(payload) else None)
    if qerr:
        return name, False, qerr
    fails = []
    pos = 0
    for want in read_text(base + ".expect").splitlines():
        if not want:
            continue
        idx = out.find(want, pos)
        if idx < 0:
            fails.append("缺少输出行：%r（实际输出见下）" % want)
        else:
            pos = idx + len(want)
    want_exit = read_text(base + ".exit").strip()
    if want_exit:
        want_rc = (int(want_exit, 0) << 1) | 1
        if rc != want_rc:
            fails.append("退出码 %s，期望 %s（isa-debug-exit 写 %s）"
                         % (rc, want_rc, want_exit))
    if fails:
        return name, False, "\n".join(fails) + "\n--- QEMU 输出 ---\n" + out
    return name, True, out


def main(argv):
    if not os.path.isdir(OUT):
        os.makedirs(OUT)
    keep = "--keep" in argv
    picks = [a for a in argv if not a.startswith("-")]
    cases = sorted(glob.glob(os.path.join(HERE, "*.impor")))
    if picks:
        cases = [c for c in cases if any(p in os.path.basename(c) for p in picks)]
    if not cases:
        print("没有匹配的内核用例")
        return 0
    ok = bad = 0
    for src in cases:
        name, passed, info = check_one(src, keep)
        if passed:
            ok += 1
            print("PASS %-16s %s" % (name, info.strip().replace("\n", " | ")[:110]))
        else:
            bad += 1
            print("FAIL %-16s\n%s" % (name, info))
    print("\n%d 个用例，%d 通过，%d 失败" % (ok + bad, ok, bad))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
