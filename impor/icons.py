# -*- coding: utf-8 -*-
"""应用图标装载：Windows 用多尺寸 .ico，其他平台退回 PNG。"""
import os
import sys
import tkinter as tk

_ICON_DIR_CACHE = None
# Windows 上「主窗口已经设过默认图标」的标记：设过之后，后续 Toplevel 会自动继承，
# 不必每家再 iconbitmap 一次（实测每次 20~35ms，40 多个对话框加起来是秒级）。
_WIN_DEFAULT_SET = False


def _icon_dir():
    global _ICON_DIR_CACHE
    if _ICON_DIR_CACHE:
        return _ICON_DIR_CACHE
    candidates = []
    env = os.environ.get("IMPOR_ICON_DIR")
    if env:
        candidates.append(env)
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(here, "assets", "icons"))
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, "impor", "assets", "icons"))
        candidates.append(os.path.join(meipass, "assets", "icons"))
    for path in candidates:
        if os.path.isdir(path):
            _ICON_DIR_CACHE = path
            return path
    return candidates[-1]


def icon_paths():
    base = _icon_dir()
    return os.path.join(base, "impor.ico"), os.path.join(base, "impor-256.png")


def apply_window_icon(win, root=False):
    """给窗口设置 Impor 图标；失败静默，不影响启动。

    性能约定（5.17.0）：Windows 上只在主窗口设一次图标并登记为默认值，
    其余 Toplevel 自动继承，直接返回，不再逐个 iconbitmap / PhotoImage。
    """
    global _WIN_DEFAULT_SET
    ico, png = icon_paths()
    if sys.platform == "win32" and os.path.exists(ico):
        if not root:
            # Toplevel：主窗口已登记默认图标就什么都不用做
            return _WIN_DEFAULT_SET
        ok = False
        try:
            win.iconbitmap(ico)          # 当前窗口
            ok = True
        except Exception:
            pass
        try:
            win.iconbitmap(default=ico)   # 后续 Toplevel 的默认
            _WIN_DEFAULT_SET = True
        except Exception:
            pass
        return ok
    ok = False
    try:
        if os.path.exists(png):
            photo = tk.PhotoImage(file=png)
            win.iconphoto(False, photo)
            win._impor_icon_photo = photo   # 防止被 GC
            ok = True
    except Exception:
        pass
    return ok
