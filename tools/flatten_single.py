"""把带 import 的 .impor 拍平成「无 import 单文件」，喂给 C 后端（impor build）。

C 后端（完整 Val 模型）拒绝 `import`，但它支持 dict / ffi / 字符串 / 数组 / 线程 /
try。所以我们在这里做一件事：递归展开 `import std.X as Y` 的依赖闭包，给每个模块的
顶层名字（def / var / const）加前缀 `X__`，模块内引用和调用方的 `Y.name` 一起改，
然后按拓扑序拼成一个文件。字符串与注释不做替换。

用法：
    python tools/flatten_single.py apps/impor_httpbin/server.impor -o out/server_flat.impor
"""

import argparse
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STD = os.path.join(ROOT, "impor", "std")

IMPORT_RE = re.compile(r"^import\s+std\.(\w+)\s+as\s+(\w+)\s*$")
DEF_RE = re.compile(r"^(?:export\s+)?def\s+(\w+)")
VAR_RE = re.compile(r"^(?:export\s+)?var\s+(\w+)")
CONST_RE = re.compile(r"^(?:export\s+)?const\s+(\w+)")
IDENT_RE = re.compile(r"[A-Za-z_]\w*")


def strip_comments_and_strings(line):
    """把字符串内容与注释替换成等长的空格（长度不变，偏移可直接对齐原文）。"""
    out = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == '"':
            out.append(" ")
            i += 1
            while i < n:
                if line[i] == "\\" and i + 1 < n:
                    out.append("  ")
                    i += 2
                    continue
                if line[i] == '"':
                    out.append(" ")
                    i += 1
                    break
                out.append(" ")
                i += 1
            continue
        if ch == "#" or (ch == "/" and i + 1 < n and line[i + 1] == "/"):
            out.append(" " * (n - i))
            i = n
            break
        out.append(ch)
        i += 1
    return "".join(out)


def top_names(src):
    """只看**顶格**的 def / var / const：缩进的是函数内局部名，不能加模块前缀。"""
    names = set()
    for line in src.splitlines():
        if line[:1] in (" ", "\t"):
            continue
        m = DEF_RE.match(line) or VAR_RE.match(line) or CONST_RE.match(line)
        if m:
            names.add(m.group(1))
    return names


def rename_line(line, own_names, alias_map, prefix):
    """把一行的标识符按规则替换：Y.name → Y__name；own 顶层名字 → prefix+name。"""
    code = strip_comments_and_strings(line)
    if not code.strip():
        return line
    parts = []
    pos = 0
    consumed = 0
    for m in IDENT_RE.finditer(code):
        word = m.group(0)
        start, end = m.start(), m.end()
        if start < consumed:
            continue
        prev = code[start - 1] if start > 0 else ""
        if prev == ".":
            continue
        repl = None
        nxt_end = end
        if word in alias_map:
            if code[end:end + 1] == ".":
                tail = IDENT_RE.match(code, end + 1)
                if tail:
                    repl = "%s__%s" % (alias_map[word], tail.group(0))
                    nxt_end = tail.end()
        if repl is None and word in own_names:
            repl = prefix + word
        if repl is None:
            continue
        parts.append(line[pos:start])
        parts.append(repl)
        pos = nxt_end
        consumed = nxt_end
    if not parts:
        return line
    parts.append(line[pos:])
    return "".join(parts)


def load_module(name, order, seen):
    if name in seen:
        return
    seen[name] = True
    path = os.path.join(STD, name + ".impor")
    if not os.path.isfile(path):
        raise SystemExit("找不到 std 模块：%s" % path)
    with open(path, encoding="utf-8") as f:
        src = f.read()
    # 先递归依赖，再轮到自己（拓扑序）
    for line in src.splitlines():
        m = IMPORT_RE.match(line.strip())
        if m and m.group(1) != name:
            load_module(m.group(1), order, seen)
    order.append((name, src, path))


def flatten(entry):
    order = []
    seen = {}
    with open(entry, encoding="utf-8") as f:
        app_src = f.read()
    for line in app_src.splitlines():
        m = IMPORT_RE.match(line.strip())
        if m:
            load_module(m.group(1), order, seen)

    chunks = []
    for name, src, path in order:
        alias_map = {}
        body = []
        for line in src.splitlines():
            m = IMPORT_RE.match(line.strip())
            if m:
                alias_map[m.group(2)] = "m_" + m.group(1)
                continue
            if line.strip().startswith("export "):
                line = line.strip()[len("export "):]
            body.append(line)
        own = top_names("\n".join(body))
        prefix = "m_%s__" % name
        fixed = [rename_line(l, own, alias_map, prefix) for l in body]
        chunks.append("# ---- std.%s（拍平自 %s）----" % (name, os.path.relpath(path, ROOT)))
        chunks.append("\n".join(fixed))

    alias_map = {}
    body = []
    for line in app_src.splitlines():
        m = IMPORT_RE.match(line.strip())
        if m:
            alias_map[m.group(2)] = "m_" + m.group(1)
            continue
        body.append(line)
    own = top_names("\n".join(body))
    # 入口文件的顶层名字不加前缀（保持 main() 原名）
    fixed = [rename_line(l, set(), alias_map, "") for l in body]
    chunks.append("# ---- 入口 ----")
    chunks.append("\n".join(fixed))
    return "\n\n".join(chunks) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("entry")
    ap.add_argument("-o", "--out", required=True)
    a = ap.parse_args()
    text = flatten(a.entry)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(text)
    print("已拍平：%s（%d 行）" % (a.out, text.count("\n")))


if __name__ == "__main__":
    sys.exit(main())
