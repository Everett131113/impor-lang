# -*- coding: utf-8 -*-
"""编辑器剩余热点探测：诊断、补全、行内标记、打开。

只测「上一轮优化没覆盖到」的路径，输出单进程内可复现的毫秒数。
    python tools/bench_editor_rest.py
"""
import os
import sys
import time
import tkinter as tk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import impor.editor as ed  # noqa: E402
from impor.editor_pane import EditorPane  # noqa: E402
from bench_editor_perf import FakeApp, make_source  # noqa: E402


def ms(fn, rounds=3):
    best = None
    for _ in range(rounds):
        t = time.perf_counter()
        out = fn()
        d = (time.perf_counter() - t) * 1000
        best = d if best is None else min(best, d)
    return best, out


def main():
    root = tk.Tk()
    root.geometry("1280x800+4000+2000")
    try:
        root.attributes("-alpha", 0.0)
    except Exception:
        root.withdraw()
    root.update()

    class Dummy:
        pass

    print("%-10s %-28s %10s" % ("行数", "项目", "毫秒"))
    for lines in (2000, 8000, 13000):
        src = make_source(lines)
        print("--- %d 行 / %.0f KB ---" % (src.count("\n") + 1, len(src) / 1024))

        # 1) 诊断（后台线程里跑的就是这个；Python 解析器全程持有 GIL）
        t_lint, out = ms(lambda: ed.App._collect_lint(Dummy(), src, "bench.impor"), rounds=2)
        print("%-10s %-28s %10.1f" % (lines, "_collect_lint 全文诊断", t_lint))

        # 2) 打开：构造 EditorPane（Tk 灌文本 + 首帧）
        app = FakeApp()
        def build():
            p = EditorPane(root, app, path=os.path.join(ROOT, "bench_case.impor"), content=src)
            p.pack(fill="both", expand=True)
            root.update()
            if getattr(p, "_hl_job", None):
                try: p.after_cancel(p._hl_job)
                except Exception: pass
            p.highlight()
            root.update()
            return p
        t_open, pane = ms(build, rounds=2)
        print("%-10s %-28s %10.1f" % (lines, "打开（构造+首帧）", t_open))

        # 3) 裸 Tk 灌同一份文本，看打开里 Tk 占多少
        txt = tk.Text(root, undo=True, autoseparators=True, maxundo=-1)
        def raw_insert():
            txt.delete("1.0", "end")
            txt.insert("1.0", src)
            root.update_idletasks()
        t_raw, _ = ms(raw_insert, rounds=2)
        print("%-10s %-28s %10.1f" % (lines, "其中 Tk 灌文本(undo on)", t_raw))

        txt.configure(undo=False, autoseparators=False)
        def raw_insert2():
            txt.delete("1.0", "end")
            txt.insert("1.0", src)
            root.update_idletasks()
        t_raw2, _ = ms(raw_insert2, rounds=2)
        print("%-10s %-28s %10.1f" % (lines, "其中 Tk 灌文本(undo off)", t_raw2))
        txt.destroy()

        # 4) 补全符号表（每次弹补全都全文 get + 3 趟正则）
        t_sym, names = ms(pane._symbols, rounds=3)
        print("%-10s %-28s %10.1f  (%d 项)" % (lines, "_symbols 补全符号表", t_sym, len(names)))

        # 5) 行内诊断打标（每次诊断结果回来都做：4 个 tag 全文清理 + 80 处 tag_add）
        marks = [(i * 37 % max(1, src.count("\n")), 3, "warn") for i in range(80)]
        def apply_inline():
            ed.App._apply_inline_diagnostics(Dummy(), pane, marks)
            root.update_idletasks()
        try:
            t_inl, _ = ms(apply_inline, rounds=3)
            print("%-10s %-28s %10.1f" % (lines, "_apply_inline_diagnostics", t_inl))
        except Exception as exc:
            print("%-10s %-28s %10s" % (lines, "_apply_inline_diagnostics", "ERR %s" % exc))

        # 6) 缩略图（已知 FLOW_WORDS 未注入）
        if getattr(pane, "minimap", None):
            try:
                t_mm, _ = ms(pane.minimap.redraw_map, rounds=1)
                print("%-10s %-28s %10.1f" % (lines, "minimap.redraw_map", t_mm))
            except Exception as exc:
                print("%-10s %-28s %10s" % (lines, "minimap.redraw_map", "ERR %s: %s" % (type(exc).__name__, exc)))

        pane.destroy()
        root.update()

    root.destroy()


if __name__ == "__main__":
    main()
