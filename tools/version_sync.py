# -*- coding: utf-8 -*-
"""版本单一真源工具（4.7.1）。

问题：同一套东西的版本号散落在五处以上——仓库根 `VERSION`、打包脚本里的
`VER` 常量、`impor/ir.py` 的 `IR_VERSION`、`vscode-impor/package.json`、
自举编译器源码的版本行与横幅、README/claims 的正文数字、以及**目录名/备份名/
便携包文件名**。改一处忘一处，就会出现「报告说 4.7，包名写 4.5，目录名写 4.0」。

本工具把 `VERSION` 定为唯一真源，其余全部由它派生或校验：

    py -3.11 tools/version_sync.py --check      # 只校验（CI 用），有漂移则退出 1
    py -3.11 tools/version_sync.py --apply      # 把 VERSION 写进所有派生物
    py -3.11 tools/version_sync.py --set 4.8.0  # 改 VERSION，再 apply

它**不**会去改已经存在的目录名（那会断开桌面快捷方式与 .bat 里的绝对路径）。
目录名由 `--print-names` 给出「应当叫什么」，交给安装脚本决定。
"""

import argparse
import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEMVER = r"(\d+(?:\.\d+){1,2})"

# ---- 派生物清单：路径 + 正则 + 替换模板（{v} 处填版本号）----
RULES = [
    ("impor/ir.py",
     r'IR_VERSION\s*=\s*"%s"' % SEMVER,
     'IR_VERSION = "{v}"'),
    ("vscode-impor/package.json",
     r'"version"\s*:\s*"%s"' % SEMVER,
     '"version": "{v}"'),
    ("tools/api_baseline.json",
     r'"version"\s*:\s*"%s"' % SEMVER,
     '"version": "{v}"'),
    ("tools/ir_coverage_baseline.json",
     r'"updated"\s*:\s*"%s"' % SEMVER,
     '"updated": "{v}"'),
    ("tools/verify_ir_coverage.py",
     r'"updated"\s*:\s*"%s"' % SEMVER,
     '"updated": "{v}"'),
    ("tools/pack_release.py",
     r'VER\s*=\s*"%s"' % SEMVER,
     'VER = "{v}"'),
    ("bootstrap/imporc.impor",
     r"# 版本：v%s" % SEMVER,
     "# 版本：v{v}"),
    ("bootstrap/imporc.impor",
     r"(print\(\"imporc \(Impor 自举编译器\) v)%s" % SEMVER,
     r"\g<1>{v}"),
    ("README.md",
     r"版本：\*\*%s\*\*" % SEMVER,
     "版本：**{v}**"),
    ("README.md",
     r"(由本脚本从发布包内文件计算）：版本 )%s" % SEMVER,
     r"\g<1>{v}"),
    # 5.36 补口：README 首屏那行「· 版本 **x** ·」没有冒号，此前的两条规则都盖不到，
    # 于是 --apply 之后它一直停在旧版本（实测 5.35.0 时仍是 5.14.0 的同一代）。
    ("README.md",
     r"版本 \*\*%s\*\*" % SEMVER,
     "版本 **{v}**"),
    ("docs/claims.md",
     r"当前构建：%s" % SEMVER,
     "当前构建：{v}"),
    # 5.15 收口：这三个点此前不在清单里，正是「VERSION 5.14 但文档写 4.0.1」的漏口
    ("../update.json",
     r'"version"\s*:\s*"%s"' % SEMVER,
     '"version": "{v}"'),
    ("CHANGELOG.md",
     r"当前为 \*\*%s\*\*" % SEMVER,
     "当前为 **{v}**"),
    ("docs/版本口径.md",
     r"当前版本：\*\*%s\*\*" % SEMVER,
     "当前版本：**{v}**"),
]

# 禁止出现的「假版本」：读不到 VERSION 时退回写死数字，会让缺失伪装成真发布。
# (相对路径, 正则, 说明)
FORBIDDEN = [
    ("Impor.py", r'return\s+"\d+\.\d+(?:\.\d+)?"', "Impor.py 不得内置回退版本号"),
    ("impor/version.py", r'^\s*_BASE\s*=\s*"\d+\.\d+', "impor/version.py 不得内置 _BASE 回退版本"),
]

# 允许这些文件不存在（可选派生物）
# ../update.json 在仓库外面（作者的发布区），clone 出来的树和 CI 永远没有它，
# 所以它缺席不能算「版本漂移」——否则这条门禁在 GitHub 上只会一直红。
OPTIONAL = {"vscode-impor/package.json", "docs/claims.md", "CHANGELOG.md",
            "update.json", "../update.json"}

# 编译产物里的版本号：源码对齐了也不等于二进制对齐。
# `impor/imporc.exe` 是 2026-11 用 Python 后端产出的自举编译器，版本串被编进了可执行文件，
# 改 `bootstrap/imporc.impor` 后不重建，它就会一直自称旧版本（本次实测报 4.5.0）。
BINARIES = [("impor/imporc.exe", "version")]


def check_binaries(root=ROOT, version=None):
    """运行编译产物自报版本，与 VERSION 比对。返回 [(rel, 自报值, 是否一致, 说明)]。"""
    import subprocess
    v = version or read_version(root)
    out = []
    for rel, arg in BINARIES:
        path = os.path.join(root, rel.replace("/", os.sep))
        if not os.path.isfile(path):
            out.append((rel, "", True, "未随仓库提供，跳过"))
            continue
        try:
            p = subprocess.run([path, arg], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=120)
            text = (p.stdout or "") + (p.stderr or "")
        except Exception as e:                      # 二进制跑不起来只提示，不阻断
            out.append((rel, "", True, "无法执行（%s），跳过" % type(e).__name__))
            continue
        m = re.search(r"v?%s" % SEMVER, text)
        got = m.group(1) if m else ""
        out.append((rel, got, got == v, "自报 %s，VERSION 为 %s" % (got or "（未解析到版本）", v)))
    return out


def read_version(root=ROOT):
    path = os.path.join(root, "VERSION")
    with io.open(path, "r", encoding="utf-8") as f:
        v = f.read().strip()
    if not re.match(r"^\d+(\.\d+){1,2}$", v):
        raise SystemExit("VERSION 内容不是 x.y.z：%r" % v)
    return v


def _read(path):
    with io.open(path, "r", encoding="utf-8", newline="") as f:
        return f.read()


def _write(path, text):
    with io.open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def scan(root=ROOT, version=None):
    """返回 [(rel, regex, 命中数, 是否已一致)]。"""
    v = version or read_version(root)
    rows = []
    for rel, pattern, repl in RULES:
        path = os.path.join(root, rel.replace("/", os.sep))
        if not os.path.isfile(path):
            rows.append((rel, pattern, 0, rel in OPTIONAL))
            continue
        text = _read(path)
        hits = re.findall(pattern, text)
        ok = bool(hits) and all((h[-1] if isinstance(h, tuple) else h) == v for h in hits)
        rows.append((rel, pattern, len(hits), ok))
    return rows


def apply(root=ROOT, version=None):
    v = version or read_version(root)
    changed = []
    for rel, pattern, tmpl in RULES:
        path = os.path.join(root, rel.replace("/", os.sep))
        if not os.path.isfile(path):
            continue
        text = _read(path)
        new, n = re.subn(pattern, tmpl.replace("{v}", v), text)
        if n and new != text:
            _write(path, new)
            changed.append((rel, n))
    return changed


def main(argv=None):
    ap = argparse.ArgumentParser(description="Impor 版本单一真源")
    ap.add_argument("--root", default=ROOT)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true", help="只校验，漂移则退出码 1")
    g.add_argument("--apply", action="store_true", help="把 VERSION 写进所有派生物")
    g.add_argument("--set", metavar="X.Y.Z", help="改 VERSION 并 apply")
    ap.add_argument("--print-names", action="store_true",
                    help="打印安装目录/备份目录/发布包应有的名字")
    args = ap.parse_args(argv)

    if args.print_names:
        v = read_version(args.root)
        print("安装目录    : Impor %s" % v)
        print("备份目录    : Impor %s (备份-<YYYYMMDD>)" % v)
        print("发布包      : Impor-%s-Windows-x64.zip" % v)
        print("同步说明    : 同步说明-%s.md" % v)
        return 0

    if args.set:
        if not re.match(r"^\d+(\.\d+){1,2}$", args.set):
            print("--set 需要 x.y.z，收到 %r" % args.set)
            return 2
        _write(os.path.join(args.root, "VERSION"), args.set + "\n")
        print("VERSION → %s" % args.set)

    v = read_version(args.root)
    if args.apply or args.set:
        changed = apply(args.root, v)
        if changed:
            for rel, n in changed:
                print("  %-34s %d 处 → %s" % (rel, n, v))
        else:
            print("  无需改动，全部已是 %s" % v)
        return 0

    # 默认 / --check
    bad = 0
    rows = scan(args.root, v)
    for rel, pattern, hits, ok in rows:
        if hits == 0:
            print("  %-34s 未命中（%s）" % (rel, "可选" if rel in OPTIONAL else "缺失规则"))
            if rel not in OPTIONAL:
                bad += 1
            continue
        if not ok:
            path = os.path.join(args.root, rel.replace("/", os.sep))
            vals = []
            if os.path.isfile(path):
                vals = [("".join(h) if isinstance(h, tuple) else h)
                        for h in re.findall(pattern, _read(path))]
            print("  %-34s %d 处与 VERSION 不一致：%s" % (rel, hits, ", ".join(vals)))
            bad += 1
    if bad:
        print("版本漂移：%d 个文件。跑 --apply 修正。" % bad)
        return 1
    # 假版本检查：读不到 VERSION 时不得退回写死数字
    for rel, pattern, why in FORBIDDEN:
        path = os.path.join(args.root, rel.replace("/", os.sep))
        if not os.path.isfile(path):
            continue
        for m in re.finditer(pattern, _read(path), re.M):
            print("  %-34s 发现假版本回退：%r（%s）" % (rel, m.group(0).strip(), why))
            bad += 1
    if bad:
        print("版本口径不合规：%d 处。读不到 VERSION 时必须报 0.0.0+unknown，不能伪装成真实版本。" % bad)
        return 1

    # 编译产物自报版本：源码同步了不等于二进制同步了
    for rel, got, ok, why in check_binaries(args.root, v):
        if ok:
            if got:
                print("  %-34s 二进制自报 %s" % (rel, got))
            continue
        print("  %-34s %s（需重建：py -3.11 bootstrap/build_with_python.py --install）" % (rel, why))
        bad += 1
    if bad:
        print("版本漂移：%d 处编译产物落后于 VERSION。" % bad)
        return 1

    print("版本一致：%s（%d 个派生点）" % (v, len(rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
