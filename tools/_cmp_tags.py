# -*- coding: utf-8 -*-
"""临时对比脚本：同一份文本，原始实现与新实现的着色区间逐段打印。"""
import sys
import os
import tkinter as tk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import impor.editor  # noqa
print("impor from:", impor.editor.__file__)
import impor.editor_pane_old as oldmod
from impor.editor import __dict__ as _ed_ns  # noqa
oldmod.__dict__.update({k: v for k, v in _ed_ns.items() if k != "__builtins__"})
from impor.editor_pane import EditorPane
from bench_editor_perf import FakeApp

SRC = '''def f():
    /* 开始块注释
    class 假关键字
    def 假函数
    结束 */ 尾随
    s = """第一行
    第二行 def x
    第三行"""
    t = \'\'\'单引号三连
    带 var 关键字\'\'\'
    return s + t
'''

root = tk.Tk()
root.withdraw()
root.geometry("1280x800")
app = FakeApp()
pa = oldmod.EditorPane(root, app, content=SRC)
pa.pack(fill="both", expand=True)
root.update()
pa.highlight()
pb = EditorPane(root, app, content=SRC)
pb.pack(fill="both", expand=True)
root.update()
pb.highlight()

for name, p in (("OLD", pa), ("NEW", pb)):
    print("====", name)
    for tag in ("kw", "kw2", "string", "comment", "num", "op"):
        rs = p.text.tag_ranges(tag)
        out = []
        for i in range(0, len(rs), 2):
            seg = p.text.get(rs[i], rs[i + 1])
            out.append("%s..%s[%s]" % (rs[i], rs[i + 1], seg.replace("\n", "\\n")))
        print(tag, out)
