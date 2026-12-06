# -*- coding: utf-8 -*-
"""静默失败审计：语言核心不允许「except 里只剩一个 pass」。

用法：
    py -3.11 tools/silent_audit.py            # 审计，有违规退出 1
    py -3.11 tools/silent_audit.py --list     # 连合规项一起列

判定标准（写死，避免每次争论）：
1. `except X: pass` 会让错误彻底消失——语言执行路径上等于缺陷；
2. 确实应当忽略的（stdin 关闭、Ctrl-C、临时文件清理）必须在 `pass` 那行写
   `# silent-ok: 理由`，或改写为 `note_swallowed("区名")` 留痕；
3. 编辑器 UI 层（editor_*.py 等）允许静默，因为它们吞的是刷新失败一类噪音，
   不影响程序语义；名单见 UI_ALLOW。
"""
import argparse
import ast
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "impor")

# 允许静默的 UI/表现层文件（不影响语言语义）
UI_ALLOW = {
    "editor.py", "editor_pane.py", "editor_runtime.py", "editor_panels.py",
    "editor_virtual.py", "editor_uia.py", "editor_groups.py", "editor_dialogs.py",
    "editor_widgets.py", "editor_graph.py", "editor_graph_ui.py", "editor_search.py",
    "editor_search_ui.py", "editor_sync.py", "editor_theme.py", "studio_ext.py",
    "splash.py", "icons.py", "keymap.py", "i18n.py", "peicon.py", "plugin_host.py",
    "ai_assist.py",
}

# sys.exit(0) 只允许出现在这几处：程序正常结束的语义
EXIT0_ALLOW = {
    ("runtime.py", "ExitScriptExc"),
}


def _source_lines(path):
    with io.open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read().splitlines()


def audit_file(path):
    """返回 [(lineno, 说明)]。"""
    lines = _source_lines(path)
    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError as e:
        return [(e.lineno or 0, "无法解析：%s" % e.msg)]
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Try, getattr(ast, "TryStar", ast.Try))):
            continue
        for handler in node.handlers:
            if len(handler.body) != 1 or not isinstance(handler.body[0], ast.Pass):
                continue
            ln = handler.body[0].lineno
            text = lines[ln - 1] if 0 < ln <= len(lines) else ""
            if "silent-ok" in text:
                continue
            out.append((ln, "except 块只有 pass，异常被彻底吞掉：%s" % text.strip()))
    for i, text in enumerate(lines, 1):
        if "sys.exit(0)" not in text:
            continue
        window = "\n".join(lines[max(0, i - 4):i])
        if any(marker in window for marker in ("ExitScriptExc", "正常退出", "silent-ok")):
            continue
        out.append((i, "sys.exit(0) 会把失败伪装成成功：%s" % text.strip()))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="静默失败审计")
    ap.add_argument("--list", action="store_true", help="连合规文件一起列")
    ap.add_argument("--root", default=ROOT)
    args = ap.parse_args(argv)

    pkg = os.path.join(args.root, "impor")
    if not os.path.isdir(pkg):
        print("找不到 impor 包目录：%s" % pkg)
        return 2

    violations = 0
    skipped = 0
    for name in sorted(os.listdir(pkg)):
        if not name.endswith(".py"):
            continue
        path = os.path.join(pkg, name)
        issues = audit_file(path)
        if name in UI_ALLOW:
            skipped += len(issues)
            if args.list and issues:
                print("[UI 允许] %-22s %d 处静默" % (name, len(issues)))
            continue
        for ln, msg in issues:
            print("%s:%d  %s" % (name, ln, msg))
            violations += 1

    print("")
    print("语言核心违规：%d 处；UI 层允许：%d 处" % (violations, skipped))
    if violations:
        print("处理办法：能记账的写 note_swallowed(\"区名\")；确实该忽略的在 pass 后写 `# silent-ok: 理由`。")
        return 1
    print("语言核心无静默失败。")
    return 0


if __name__ == "__main__":
    sys.exit(main())