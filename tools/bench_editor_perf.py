# -*- coding: utf-8 -*-
"""编辑器交互性能基准：同一进程内新旧实现并排测，排除机器漂移。

指标只取用户能感知的三段：
  open    —— 打开文件：Text 灌入 + 首帧高亮
  typing  —— 按一次键的完整一轮（插入 → 重绘 → 高亮 → 重绘）
  scroll  —— 滚一屏后的重绘

用法：
    python tools/bench_editor_perf.py                 # 新旧并排打表
    python tools/bench_editor_perf.py --new-only      # 只测当前实现
    python tools/bench_editor_perf.py --json out.json # 落盘

对照实现取自 tools/_editor_pane_baseline.py（优化前的原始文件）。
"""
import argparse
import importlib.util
import json
import os
import statistics
import sys
import time
import tkinter as tk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import impor.editor  # noqa: E402,F401  完成模块命名空间桥接
from impor.editor_pane import EditorPane  # noqa: E402

BASELINE_FILE = os.path.join(ROOT, "tools", "_editor_pane_baseline.py")


class FakeIndex:
    """symbol_index 替身：真实实现依赖整个工程目录扫描。"""

    def semantic_positions(self, path, content):
        return {}


class FakeApp:
    mono = "Consolas"
    font_size = 11
    inlay_hints = True
    word_wrap = False
    show_minimap = True
    semantic_highlight = True
    split_pane = None
    _last_coverage = None
    _coverage_exec = set()
    _coverage_offset = 0
    _coverage_target = None

    def __init__(self):
        self.index = FakeIndex()
        self.dirty_calls = 0

    def mark_dirty(self, pane):
        self.dirty_calls += 1

    def toast(self, *a, **k):
        pass

    def update_status(self):
        pass

    def _refresh_outline(self):
        pass

    def _sync_live(self, pane):
        pass

    def open_path_at(self, *a):
        pass

    def _apply_lint(self, *a):
        pass

    def _collect_lint(self, *a):
        pass


def load_baseline():
    """把优化前的实现按包内子模块名加载，让相对 import 正常工作。"""
    if not os.path.isfile(BASELINE_FILE):
        return None
    spec = importlib.util.spec_from_file_location("impor.editor_pane_baseline", BASELINE_FILE)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["impor.editor_pane_baseline"] = mod
    spec.loader.exec_module(mod)
    cls = mod.EditorPane   # 先抓住旧类，再注入命名空间（避免被新类覆盖）
    # 与 editor.py 的命名空间桥接保持一致（BRACKET_COLORS 等来自编辑器包）
    from impor.editor import __dict__ as ed_ns
    mod.__dict__.update({k: v for k, v in ed_ns.items() if k != "__builtins__"})
    return cls


def make_source(lines, seed=7):
    """生成带关键字/字符串/注释/中文标识符的 Impor 源码，行密度接近真实工程。"""
    import random
    rnd = random.Random(seed)
    body = []
    n_funcs = max(1, lines // 40)
    per = max(6, lines // n_funcs)
    for f in range(n_funcs):
        body.append(f"# 模块 {f}：生成于基准脚本，用于模拟真实工程行密度")
        body.append(f"def func_{f}(a, b):")
        body.append(f'    """文档注释：func_{f} 的说明。"""')
        for i in range(per):
            kind = i % 6
            if kind == 0:
                body.append(f"    var 变量_{f}_{i} = {rnd.randint(1, 999)} + {rnd.randint(1, 99)}")
            elif kind == 1:
                body.append(f'    print("数值 {f}-{i} =", 变量_{f}_{i})')
            elif kind == 2:
                body.append(f"    if 变量_{f}_{i} > {rnd.randint(10, 500)}:")
                body.append(f"        set 结果_{i} = 变量_{f}_{i} * 2")
            elif kind == 3:
                body.append("    for k in range(0, 10):")
                body.append(f"        # 循环体 {i}，注释用于检验注释着色")
                body.append(f"        结果_{i} = 结果_{i} + k")
            elif kind == 4:
                body.append(f'    s = "{f}:{i}" + str(变量_{f}_{i})  # 行尾注释')
            else:
                body.append(f"    return 变量_{f}_{i}")
        body.append("")
    return "\n".join(body)


def pct(vals, p):
    if not vals:
        return 0.0
    k = max(0, min(len(vals) - 1, int(round((len(vals) - 1) * p))))
    return sorted(vals)[k]


def bench_case(root, cls, lines, iters=40, seed=7):
    app = FakeApp()
    src = make_source(lines, seed)
    total = src.count("\n") + 1

    t0 = time.perf_counter()
    pane = cls(root, app, path=os.path.join(ROOT, "bench_case.impor"), content=src)
    pane.pack(fill="both", expand=True)
    root.update()
    if getattr(pane, "_hl_job", None):
        try:
            pane.after_cancel(pane._hl_job)
        except Exception:
            pass
    pane.highlight()
    root.update()
    open_ms = (time.perf_counter() - t0) * 1000   # 构造 + 首次布局 + 首次高亮

    t = pane.text
    mid = max(1, total // 2)
    t.mark_set("insert", f"{mid}.0")
    t.see("insert")
    root.update()

    typing = []
    keypath = []
    lineno = []
    for _ in range(iters):
        a = time.perf_counter()
        t.insert("insert", "x")
        root.update_idletasks()
        pane.highlight()
        root.update_idletasks()
        b = time.perf_counter()
        typing.append((b - a) * 1000)                 # 插入 + 高亮
        pane.redraw_lineno()
        root.update_idletasks()
        keypath.append((time.perf_counter() - a) * 1000)   # 插入 + 高亮 + 行号栏
        t.delete("insert-1c", "insert")
        root.update_idletasks()
        a = time.perf_counter()
        pane.redraw_lineno()                          # 内容已变，必然真重绘
        root.update_idletasks()
        lineno.append((time.perf_counter() - a) * 1000)

    scroll = []
    for _ in range(max(8, iters // 3)):
        t.yview_scroll(12, "units")
        root.update_idletasks()
        a = time.perf_counter()
        pane.highlight()
        root.update_idletasks()
        scroll.append((time.perf_counter() - a) * 1000)

    pane.destroy()
    root.update()

    return {
        "lines": total,
        "chars": len(src),
        "open_ms": round(open_ms, 1),
        "typing_ms_p50": round(pct(typing, 0.5), 2),
        "typing_ms_p95": round(pct(typing, 0.95), 2),
        "scroll_ms_p50": round(pct(scroll, 0.5), 2),
        "scroll_ms_p95": round(pct(scroll, 0.95), 2),
        "lineno_ms_p50": round(pct(lineno, 0.5), 2),
        "keypath_ms_p50": round(pct(keypath, 0.5), 2),
        "keypath_ms_p95": round(pct(keypath, 0.95), 2),
    }


METRICS = ("open_ms", "typing_ms_p50", "typing_ms_p95",
           "scroll_ms_p50", "scroll_ms_p95", "lineno_ms_p50",
           "keypath_ms_p50", "keypath_ms_p95")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json")
    ap.add_argument("--new-only", action="store_true")
    ap.add_argument("--iters", type=int, default=40)
    ap.add_argument("--rounds", type=int, default=2)
    args = ap.parse_args()

    old_cls = None if args.new_only else load_baseline()

    root = tk.Tk()
    root.geometry("1280x800+4000+2000")   # 屏幕外摆开，保持真实布局尺寸
    try:
        root.attributes("-alpha", 0.0)    # 全透明，不闪窗
    except Exception:
        root.withdraw()
    root.update()

    rows = []
    for lines in (400, 2000, 8000):
        best = {}
        for _ in range(args.rounds):
            if old_cls is not None:
                r = bench_case(root, old_cls, lines, iters=args.iters)
                best.setdefault("old", r)
                for k in METRICS:
                    if k in best["old"]:
                        best["old"][k] = min(best["old"][k], r[k])
            r = bench_case(root, EditorPane, lines, iters=args.iters)
            best.setdefault("new", r)
            for k in METRICS:
                if k in best["new"]:
                    best["new"][k] = min(best["new"][k], r[k])
        rows.append(best)
        print(json.dumps(best, ensure_ascii=False))

    root.destroy()

    if old_cls is not None:
        print("\n%-6s %-16s %10s %10s %9s" % ("行数", "指标", "优化前(ms)", "优化后(ms)", "提速"))
        for r in rows:
            o, n = r.get("old"), r["new"]
            for k in METRICS:
                if k not in o:
                    continue
                gain = (o[k] - n[k]) / o[k] * 100 if o[k] else 0
                print("%-6d %-16s %10.2f %10.2f %8.1f%%" % (n["lines"], k, o[k], n[k], gain))

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"rows": rows}, f, ensure_ascii=False, indent=1)
        print("->", args.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
