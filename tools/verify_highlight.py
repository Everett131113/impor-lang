# -*- coding: utf-8 -*-
"""高亮一致性校验：证明「增量高亮」与「整篇重铺」的着色结果逐字符相同。

做法：同一份内容，
  A 面板 —— 边打字边增量高亮（走被优化的热路径）
  B 面板 —— 直接灌入最终文本后整篇高亮
分别导出每个语法 tag 的全部区间，逐 tag 比对；折叠结构也一并比对。
任何一处不一致即 exit 1。

用法：
    python tools/verify_highlight.py            # 全部样例
    python tools/verify_highlight.py --dump x.json   # 落盘（用于跨版本对比）
"""
import argparse
import json
import os
import sys
import tkinter as tk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import impor.editor  # noqa: E402,F401  完成模块命名空间桥接
try:
    from impor.editor_pane import _HL_TAGS
except ImportError:  # 兼容未优化的旧版实现（无 _HL_TAGS 常量）
    _HL_TAGS = ("kw", "kw2", "builtin", "string", "num", "comment", "doc", "func", "cls", "decl",
                "op", "sem", "sem_var", "sem_param", "sem_field", "sem_module",
                "br0", "br1", "br2", "br3")
from impor.editor_pane import EditorPane  # noqa: E402
from bench_editor_perf import FakeApp, make_source  # noqa: E402

SAMPLES = {}

SAMPLES["基础语法"] = """# 注释行
## 文档注释
def add(a, b):
    \"\"\"三引号文档串\"\"\"
    var 结果 = a + b   # 行尾注释
    if 结果 > 10:
        print("大数", 结果)
    return 结果

class Person:
    var 名字 = "无名"
    def speak(self):
        /* 块注释
           跨行继续 */
        return self.名字 + "!"
"""

SAMPLES["块注释与三引号跨行"] = """def f():
    /* 开始块注释
    class 假关键字
    def 假函数
    结束 */ 尾随
    s = \"\"\"第一行
    第二行 def x
    第三行\"\"\"
    t = '''单引号三连
    带 var 关键字'''
    return s + t
"""

SAMPLES["括号与运算符"] = """def g(x):
    var y = ((x + 1) * (x - 2)) / (x % 3)
    var z = [1, 2, 3][0] + {"a": 1}["a"]
    var flag = x >= 10 && y != 0 || !flag
    return y
"""

SAMPLES["中文标识符"] = """def 计算(数值, 倍数):
    var 加倍 = 数值 * 倍数
    var 文本 = "中文串" + str(加倍)
    return 文本
"""

SAMPLES["声明与调用"] = """var 全局 = 1
set 另一个 = 2
const 常量 = 3
let 局部 = 4
def make(x):
    var obj = class Foo(x)
    obj.method(1)
    return obj
"""


def dump(pane):
    out = {}
    t = pane.text
    for tag in _HL_TAGS:
        ranges = t.tag_ranges(tag)
        out[tag] = [f"{ranges[i]}-{ranges[i + 1]}" for i in range(0, len(ranges), 2)]
    out["__folds__"] = {str(k): v for k, v in sorted(pane._fold_ranges.items())}
    return out


def typed_copy(root, src, edits):
    """A 面板：逐字符输入，每次输入后走一次增量高亮。"""
    app = FakeApp()
    pane = EditorPane(root, app, path=os.path.join(ROOT, "verify.impor"), content=src)
    pane.pack(fill="both", expand=True)
    root.update()
    pane.highlight()
    t = pane.text
    for pos, ch in edits:
        t.mark_set("insert", pos)
        t.insert("insert", ch)
        pane.highlight()
    # 真实编辑器里折叠由 450ms 空闲任务收敛；这里直接等价触发一次
    getattr(pane, "_recompute_folds", lambda: None)()
    root.update()
    res = dump(pane)
    final = t.get("1.0", "end-1c")
    pane.destroy()
    root.update()
    return res, final


def fresh_copy(root, src, cls=None):
    app = FakeApp()
    pane = (cls or EditorPane)(root, app, path=os.path.join(ROOT, "verify.impor"), content=src)
    pane.pack(fill="both", expand=True)
    root.update()
    pane.highlight()
    getattr(pane, "_recompute_folds", lambda: None)()
    root.update()
    res = dump(pane)
    pane.destroy()
    root.update()
    return res


def edit_plan(lines):
    """在中部插入若干字符/换行，制造结构变化；返回 [(位置, 字符)]。"""
    mid = max(1, lines // 2)
    plan = []
    for i, ch in enumerate("xy1([]{}\"'#/*"):
        plan.append((f"{mid + i % 6}.2", ch))
    plan.append((f"{mid + 2}.0", "\n"))
    plan.append((f"{mid + 3}.0", "def 新增行(a):\n"))
    plan.append((f"{mid + 8}.0", "    "))
    return plan


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dump")
    ap.add_argument("--compare-old", action="store_true",
                    help="把 imppor/editor_pane_old.py（原始实现）作为参照，验证着色逐区间相同")
    ap.add_argument("--lines", type=int, default=180)
    args = ap.parse_args()

    ref_cls = None
    if args.compare_old:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "impor.editor_pane_baseline", os.path.join(ROOT, "tools", "_editor_pane_baseline.py"))
        oldmod = importlib.util.module_from_spec(spec)
        sys.modules["impor.editor_pane_baseline"] = oldmod
        spec.loader.exec_module(oldmod)
        ref_cls = oldmod.EditorPane
        from impor.editor import __dict__ as _ed_ns
        oldmod.__dict__.update({k: v for k, v in _ed_ns.items() if k != "__builtins__"})

    root = tk.Tk()
    root.withdraw()
    root.geometry("1280x800")

    all_dumps = {}
    failures = 0
    cases = list(SAMPLES.items()) + [("生成样本", make_source(args.lines))]
    for name, src in cases:
        lines = src.count("\n") + 1
        a, final = typed_copy(root, src, edit_plan(lines))
        # B 面板按同一终点整篇重铺；窗口位置一致（都未滚动）
        b = fresh_copy(root, final, ref_cls)
        all_dumps[name] = {"incremental": a, "fresh": b, "final": final}
        diffs = [tag for tag in a if tag != "__folds__" and a[tag] != b.get(tag)]
        if a["__folds__"] != b.get("__folds__"):
            diffs.append("__folds__")
        if diffs:
            failures += 1
            print("FAIL", name, "diff tags:", diffs[:6])
            for tag in diffs[:2]:
                if tag == "__folds__":
                    print("   折叠 incremental:", a[tag], "fresh:", b.get(tag))
                else:
                    print("  ", tag, "incremental:", a[tag][:4], "... fresh:", b.get(tag, [])[:4])
        else:
            print("OK  ", name, "tags:", sum(len(v) // 2 for k, v in a.items() if k != "__folds__"))

    root.destroy()
    if args.dump:
        with open(args.dump, "w", encoding="utf-8") as f:
            json.dump(all_dumps, f, ensure_ascii=False, indent=1)
        print("dump ->", args.dump)
    print("失败用例:", failures)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
