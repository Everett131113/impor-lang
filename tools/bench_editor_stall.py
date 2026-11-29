# -*- coding: utf-8 -*-
"""编辑器「打字流」实测：诊断线程抢 GIL + 大纲整棵重建。

模拟真实输入时两条后台作业：
  - 诊断线程（300 ms 后起，跑 _collect_lint）
  - 大纲重建（500 ms 后起，全文 get + 逐行正则 + Treeview 插入）
    python tools/bench_editor_stall.py
"""
import os
import re
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import impor.editor as ed  # noqa: E402
from impor.editor_pane import EditorPane  # noqa: E402
from bench_editor_perf import FakeApp, make_source  # noqa: E402

OUTLINE_RE = re.compile(r"^(\s*)(func|def|class|var|const|let)\s+([A-Za-z_][A-Za-z0-9_]*|[一-龥]+)")


class Dummy:
    pass


def key_latency(root, pane, n=25):
    t = pane.text
    vals = []
    t.mark_set("insert", "2.0")
    for _ in range(n):
        a = time.perf_counter()
        t.insert("insert", "x")
        root.update_idletasks()
        pane.highlight()
        root.update_idletasks()
        vals.append((time.perf_counter() - a) * 1000)
        t.delete("insert-1c", "insert")
        root.update_idletasks()
        time.sleep(0.02)
    vals.sort()
    return vals[len(vals) // 2], vals[int(len(vals) * 0.95)]


def main():
    root = tk.Tk()
    root.geometry("1280x800+4000+2000")
    try:
        root.attributes("-alpha", 0.0)
    except Exception:
        root.withdraw()
    root.update()

    print("%-22s %-34s %10s %10s" % ("规模", "场景", "按键p50", "按键p95"))
    for want in (2000, 4000):
        src = make_source(want)
        lines = src.count("\n") + 1
        app = FakeApp()
        pane = EditorPane(root, app, path=os.path.join(ROOT, "bench_case.impor"), content=src)
        pane.pack(fill="both", expand=True)
        root.update()
        if getattr(pane, "_hl_job", None):
            try:
                pane.after_cancel(pane._hl_job)
            except Exception:
                pass
        pane.highlight()
        root.update()

        tag = "%d 行 / %.0f KB" % (lines, len(src) / 1024)
        p50, p95 = key_latency(root, pane, 20)
        print("%-22s %-34s %8.2f   %8.2f" % (tag, "基线（无后台作业）", p50, p95))

        # 诊断线程在跑（真实情况：每次停顿 300 ms 就起一个全文诊断）
        stop = threading.Event()
        holder = {"runs": 0}

        def lint_loop():
            while not stop.is_set():
                ed.App._collect_lint(Dummy(), src, "bench.impor")
                holder["runs"] += 1

        th = threading.Thread(target=lint_loop, daemon=True)
        th.start()
        time.sleep(0.05)
        p50, p95 = key_latency(root, pane, 20)
        print("%-22s %-34s %8.2f   %8.2f  (%d 轮诊断)" % (tag, "同时有诊断线程跑全文 lint", p50, p95, holder["runs"]))
        stop.set()
        th.join(timeout=5)

        # 大纲重建（每次停顿 500 ms 一次）
        tree = ttk.Treeview(root)
        def outline_once():
            tree.delete(*tree.get_children())
            body = pane.text.get("1.0", "end-1c")
            for i, line in enumerate(body.split("\n"), 1):
                m = OUTLINE_RE.match(line)
                if m:
                    depth = len(m.group(1)) // 4
                    tree.insert("", tk.END, iid=str(i), text="  " * depth + m.group(2) + "  " + m.group(3))
        t0 = time.perf_counter()
        outline_once()
        root.update_idletasks()
        print("%-22s %-34s %10.1f ms" % (tag, "_refresh_outline 重建一次", (time.perf_counter() - t0) * 1000))
        tree.destroy()

        pane.destroy()
        root.update()

    root.destroy()


if __name__ == "__main__":
    main()
