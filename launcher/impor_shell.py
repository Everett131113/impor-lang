# -*- coding: utf-8 -*-
"""Impor 极速启动外壳（5.17.0）——**故意不放在 impor 包里**。

为什么单独一个文件：`import impor.xxx` 会先把 `impor/__init__.py` 整个跑一遍
（lexer + parser + interpreter，实测 0.7s）。窗口都还没出来就先等 0.7s，
「先亮窗口」就失去意义了。放在 launcher\\ 下、只依赖标准库，
进程起来后 0.1s 就能开始建窗口。

冷启动时间分布（实测，见 docs/Impor启动优化报告.md）：
    Python 解释器 + tkinter     约 0.15s
    建 Tk 根窗口                约 0.32s
    import impor.editor         约 1.3s   ← 这段时间原来屏幕上什么都没有
    建界面                      约 0.7s

所以：先画「深色空壳 + 一行提示」（约 0.6s 窗口就在屏幕上），
再在后台线程里加载编辑器内核（主线程泵消息，窗口不会假死），
最后把窗口整体交给 editor.main(root=...)。

环境变量：
    IMPOR_SLOW_BOOT=1   退回老路径（先加载再建窗），排查问题时用
    IMPOR_BOOT_TRACE=1  把各阶段耗时写进 %TEMP%\\impor-boot-trace.txt
"""

import os
import sys
import time

_T0 = time.perf_counter()

BG = "#0b0e14"
MUTED = "#6b7688"
TEXT = "#eef2f8"
DIM = "#9aa5b8"
ACCENT = "#7aa2f7"
TRACK = "#1b2130"

# 启动窗底部轮播的几行字（都是项目里实实在在的东西，不吹）
HINTS = (
    "Impor 生态：Igame · ImporWorkAI · BlockImpor",
    "纯 Impor 工具链 · Native64 编译 · SSA 优化",
    "作者 Everett131113 · GitHub 开源",
    "会话、崩溃恢复与自动保存会在后台接着跑",
)


def _trace(name):
    if (os.environ.get("IMPOR_BOOT_TRACE") or "") != "1":
        return
    try:
        path = os.path.join(os.environ.get("TEMP") or ".", "impor-boot-trace.txt")
        with open(path, "a", encoding="utf-8") as f:
            f.write("%7.3fs  %.3f  %s\n" % (time.perf_counter() - _T0, time.time(), name))
    except Exception:
        pass


def _root_dir():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(here)


def _version_text(root):
    try:
        with open(os.path.join(root, "VERSION"), "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


def _dpi():
    """必须在建 Tk 窗口之前调，否则高分屏下尺寸会算错。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Impor.I++")
        except Exception:
            pass
    except Exception:
        pass


def _work_area(root):
    if sys.platform == "win32":
        try:
            import ctypes

            class RECT(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                            ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

            r = RECT()
            ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)
            w, h = r.right - r.left, r.bottom - r.top
            if w > 400 and h > 300:
                return r.left, r.top, w, h
        except Exception:
            pass
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


class BootShell(object):
    """启动时屏幕上的那块「有内容的空壳」。

    只依赖标准库 + tkinter，构建开销 < 10ms：图标、名称、版本、进度条、
    状态文字、底部署名与实时计时。`tick()` 由主线程的泵循环反复调用，
    所以动画完全不依赖 after()，也不碰后台线程里的 Tk。
    """

    def __init__(self, root, version=""):
        self.root = root
        self.version = version or ""
        self.t0 = time.perf_counter()
        self.state = {"stage": "正在加载编辑器内核"}
        self._stage = ""
        self._dots = ""
        self._elapsed = ""
        self._hint_idx = 0
        self._widgets = []
        self._photo = None
        self._build()

    def _build(self):
        import tkinter as tk

        root = self.root
        box = tk.Frame(root, bg=BG)
        box.place(relx=0.5, rely=0.44, anchor="center")
        self._widgets.append(box)

        photo = self._load_icon(tk)
        _trace("图标已载入")
        if photo is not None:
            self._photo = photo
            tk.Label(box, image=photo, bg=BG, bd=0).pack(pady=(0, 18))

        tk.Label(box, text="Impor (I++)", bg=BG, fg=TEXT,
                 font=("Segoe UI Semibold", 28)).pack()
        sub = "I++ Code Studio" + ("  ·  v" + self.version if self.version else "")
        tk.Label(box, text=sub, bg=BG, fg=MUTED,
                 font=("Microsoft YaHei UI", 10)).pack(pady=(6, 0))

        self.bar = tk.Canvas(box, width=320, height=3, bg=BG, bd=0,
                             highlightthickness=0)
        self.bar.pack(pady=(28, 0))
        self.bar.create_rectangle(0, 0, 320, 3, fill=TRACK, width=0)
        self._fill = self.bar.create_rectangle(-90, 0, 0, 3, fill=ACCENT, width=0)

        self.status = tk.Label(box, text="正在加载编辑器内核", bg=BG, fg=DIM,
                               font=("Microsoft YaHei UI", 10))
        self.status.pack(pady=(14, 0))

        self.hint = tk.Label(box, text=HINTS[0], bg=BG, fg="#4f596b",
                             font=("Microsoft YaHei UI", 9))
        self.hint.pack(pady=(10, 0))

        foot = tk.Label(root, text="ImporLang · Everett131113", bg=BG, fg="#4d5666",
                        font=("Microsoft YaHei UI", 9))
        foot.place(x=24, rely=1.0, y=-20, anchor="w")
        self.elapsed = tk.Label(root, text="", bg=BG, fg="#4d5666",
                                font=("Consolas", 9))
        self.elapsed.place(relx=1.0, x=-24, rely=1.0, y=-20, anchor="e")
        self._widgets += [foot, self.elapsed]

    def _load_icon(self, tk):
        """图标是 256px PNG（13KB），解码很便宜；缺文件就退化成一枚文字徽标。"""
        base = os.path.join(_root_dir(), "impor", "assets", "icons")
        for name, sub in (("impor-256.png", 2), ("impor-256.png", 3),
                          ("impor-128.png", 1)):
            path = os.path.join(base, name)
            if not os.path.exists(path):
                continue
            try:
                photo = tk.PhotoImage(file=path)
                if sub > 1:
                    photo = photo.subsample(sub, sub)
                return photo
            except Exception:
                continue
        return None

    def set_stage(self, text):
        """后台线程只写这一句字符串，Tk 只在主线程的 tick() 里被碰。"""
        self.state["stage"] = text

    def tick(self):
        t = time.perf_counter() - self.t0

        # 进度条：一段亮条匀速扫过轨道，扫完接下一轮
        seg, span = 90.0, 320.0
        x = -seg + (t % 1.25) / 1.25 * (span + seg)
        try:
            self.bar.coords(self._fill, x, 0, x + seg, 3)
        except Exception:
            pass

        stage = self.state.get("stage") or ""
        dots = "." * (1 + int(t * 3) % 3)
        if stage != self._stage or dots != self._dots:
            self._stage, self._dots = stage, dots
            try:
                self.status.configure(text=stage + dots)
            except Exception:
                pass

        # 每 2.2s 换一行底部小字
        idx = int(t / 2.2) % len(HINTS)
        if idx != self._hint_idx:
            self._hint_idx = idx
            try:
                self.hint.configure(text=HINTS[idx])
            except Exception:
                pass

        text = "%.1fs" % t
        if text != self._elapsed:
            self._elapsed = text
            try:
                self.elapsed.configure(text=text)
            except Exception:
                pass

    def fail(self, text):
        try:
            self.status.configure(text=text, fg="#f7768e")
            self.bar.itemconfigure(self._fill, fill="#f7768e")
        except Exception:
            pass

    def destroy(self):
        for w in self._widgets:
            try:
                w.destroy()
            except Exception:
                pass
        self._widgets = []


def make_shell(version=""):
    """建一个已经在屏幕上、带图标与进度的启动窗，立即返回 (root, shell)。"""
    _dpi()
    import tkinter as tk

    _trace("tkiner 已 import")
    root = tk.Tk()
    _trace("Tk 根窗口已建")
    root.withdraw()
    root.configure(bg=BG)
    root.title("Impor (I++) %s · Code Studio" % version if version else "Impor (I++) · Code Studio")
    ax, ay, aw, ah = _work_area(root)
    w, h = min(1400, aw - 80), min(880, ah - 84)
    root.geometry("%dx%d+%d+%d" % (w, h, ax + max(0, (aw - w) // 2),
                                   ay + max(0, (ah - h) // 5)))
    root.minsize(min(980, w), min(620, h))
    shell = BootShell(root, version)
    _trace("启动界面内容已建好")
    root.update_idletasks()
    root.deiconify()
    root.update()          # 只刷这一帧，窗口立刻可见
    _trace("外壳已在屏幕上")
    return root, shell


def _import_editor_pumping(root, root_dir, shell=None):
    """后台线程 import，主线程泵 Tk 事件——窗口在加载期间是活的。"""
    import threading

    if root_dir not in sys.path:
        sys.path.insert(0, root_dir)
    box = {}

    def stage(text):
        if shell is not None:
            shell.set_stage(text)

    def worker():
        try:
            # 启动器用的是 pythonw -S（跳过 site，省 0.4s）。窗口已经在屏幕上了，
            # 这里再把 site 补回来，让 site-packages / .pth 和正常运行完全一致。
            stage("正在初始化 Python 环境")
            try:
                import site
                site.main()
            except Exception:
                pass
            stage("正在加载编辑器内核")
            from impor import editor
            stage("正在准备界面")
            box["editor"] = editor
        except BaseException as exc:      # noqa: BLE001 - 交回主线程抛
            box["error"] = exc

    th = threading.Thread(target=worker, name="impor-import", daemon=True)
    th.start()
    while th.is_alive():
        try:
            root.update()
            if shell is not None:
                shell.tick()       # 进度条与状态文字在主线程里动
        except Exception:
            break
        time.sleep(0.005)
    th.join()
    _trace("import impor.editor 完成")
    if "error" in box:
        raise box["error"]
    return box["editor"]


def _patch_open_on_start(editor, files):
    """App 构造完成后打开拖进来的文件。"""
    base_init = editor.App.__init__

    def patched_init(self, root, _files=files, _base=base_init):
        _base(self, root)

        def open_all():
            for path in _files:
                try:
                    self.open_path(path)
                except Exception:
                    pass

        try:
            self.root.after(150, open_all)
        except Exception:
            pass

    editor.App.__init__ = patched_init


def main(files=None):
    """先亮窗口再加载编辑器；返回 editor.main() 的退出码。"""
    root_dir = _root_dir()

    if (os.environ.get("IMPOR_SLOW_BOOT") or "").strip().lower() in ("1", "true", "yes", "on"):
        if root_dir not in sys.path:
            sys.path.insert(0, root_dir)
        from impor import editor
        return editor.main()

    root, shell = make_shell(_version_text(root_dir))
    try:
        editor = _import_editor_pumping(root, root_dir, shell)
        if files:
            _patch_open_on_start(editor, files)
        try:
            shell.destroy()
            root.update_idletasks()
        except Exception:
            pass
        return editor.main(root=root)
    except Exception:
        import traceback
        traceback.print_exc()
        try:
            shell.fail("启动失败，详情见 ~/.impor/crash.log")
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    os.chdir(_root_dir())
    files = [os.path.abspath(a) for a in sys.argv[1:] if a and os.path.isfile(a)]
    sys.exit(main(files) or 0)