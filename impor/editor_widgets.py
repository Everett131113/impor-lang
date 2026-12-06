# -*- coding: utf-8 -*-
"""Tk 自绘控件层：按钮、标签栏、活动栏、缩略图、细滚动条。

从 editor.py 拆出，只依赖主题色板和 App 暴露的接口，不持有业务状态。
"""
import os
import tkinter as tk
import tkinter.font as tkfont

from .editor_theme import THEME, DARK_THEME, LIGHT_THEME, HIGH_CONTRAST_THEME
from .i18n import tr
from .pathsafe import rel_quiet

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def round_rect(canvas, x1, y1, x2, y2, r, **kw):
    r = max(1, min(r, (x2 - x1) // 2, (y2 - y1) // 2))
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
           x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
           x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return canvas.create_polygon(pts, smooth=True, **kw)


def _debounced(widget, key, delay, fn):
    """把 <Configure> 这类高频事件合并成一次调用。

    拖动窗口边缘时 Windows 每几毫秒就发一次 Configure，每个画布都重绘一遍
    就会把整次拖动拖成几百毫秒的卡顿；合并后一次拖动只在停手后重绘一次。
    """
    job = getattr(widget, key, None)
    if job is not None:
        try:
            widget.after_cancel(job)
        except Exception:
            pass

    def _run():
        setattr(widget, key, None)
        try:
            fn()
        except Exception:
            pass

    setattr(widget, key, widget.after(delay, _run))


_BTN_FONT = None


def btn_font():
    """按钮共用字体对象。

    传 ("Microsoft YaHei UI", 9) 元组时，Tk 每次都要重新解析字体名并做一次
    CJK 字体度量，12 个按钮实测多花 40ms 左右；传 Font 对象是直接复用句柄。
    """
    global _BTN_FONT
    if _BTN_FONT is None:
        try:
            _BTN_FONT = tkfont.Font(family="Microsoft YaHei UI", size=9)
        except Exception:
            _BTN_FONT = ("Microsoft YaHei UI", 9)
    return _BTN_FONT

class FlatButton(tk.Canvas):
    """自绘圆角按钮（深色主题，hover 高亮）。"""

    def __init__(self, master, text, command=None, kind="ghost", width=None,
                 height=30, padx=14):
        self._base_bg = master.cget("bg")
        self._source_label = text
        self._fixed_width = width
        self._padx = padx
        label = tr(text)
        w = width or max(58, len(label) * 12 + padx * 2)
        super().__init__(master, width=w, height=height, bg=self._base_bg,
                         highlightthickness=0, bd=0, cursor="hand2")
        self.kind = kind
        self.label = label
        self.command = command
        self._hover = False
        self._active = True
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<Button-1>", self._press)
        self.bind("<ButtonRelease-1>", self._release)
        self._render()

    def _colors(self):
        if not self._active:
            return THEME["panel"], THEME["muted"], THEME["border"]
        if self.kind == "primary":
            bg = THEME["accent_hover"] if self._hover else THEME["accent"]
            return bg, THEME["bg"], bg
        if self.kind == "success":
            bg = THEME["green"] if not self._hover else "#b3e08a"
            return bg, THEME["bg"], bg
        if self.kind == "danger":
            bg = THEME["red"] if not self._hover else "#ffa0b2"
            return bg, THEME["bg"], bg
        bg = THEME["hover"] if self._hover else THEME["panel_alt"]
        return bg, THEME["fg"], THEME["border"]

    def _render(self):
        self.delete("all")
        w, h = int(self["width"]), int(self["height"])
        fill, fg, outline = self._colors()
        self._bg_item = round_rect(self, 1, 1, w - 1, h - 1, 6, fill=fill, outline=outline)
        self._text_item = self.create_text(w // 2, h // 2, text=self.label, fill=fg,
                                           font=btn_font())

    def _repaint(self):
        """只改颜色、不重建图元：hover 走这条路，省掉 delete/create 的 Tcl 往返。"""
        fill, fg, outline = self._colors()
        try:
            self.itemconfigure(self._bg_item, fill=fill, outline=outline)
            self.itemconfigure(self._text_item, fill=fg)
        except Exception:
            self._render()

    def _enter(self, _e=None):
        self._hover = True
        self._repaint()

    def _leave(self, _e=None):
        self._hover = False
        self._repaint()

    def _press(self, _e=None):
        self.move("all", 1, 1)

    def _release(self, e=None):
        self._repaint()
        if self._active and self.command:
            try:
                if 0 <= e.x <= int(self["width"]) and 0 <= e.y <= int(self["height"]):
                    self.command()
            except Exception:
                pass

    def set_active(self, flag):
        self._active = bool(flag)
        self._repaint()

    def set_text(self, text, translate=True):
        self._source_label = text
        self.label = tr(text) if translate else text
        if self._fixed_width is None:
            self.configure(width=max(58, len(self.label) * 12 + self._padx * 2))
        self._render()

    def retranslate(self):
        """语言切换后按原始中文标签重绘；宽度自适应时同步放宽。"""
        self.set_text(self._source_label)


class ButtonBar(tk.Canvas):
    """一排按钮画在同一个 Canvas 上（5.17.3）。

    为什么要合并：工具栏原来 11 个按钮 = 11 个 Canvas + 11 个内嵌文本图元，
    每次拖窗口改尺寸，Tk 都要把这 11 个子控件逐个重新定位重绘。合并成 1 个 Canvas
    之后，改尺寸只剩「一个 Canvas 换大小」，按钮位置在 Canvas 内部由坐标决定。

    对外接口和 FlatButton 保持一致（set_text / set_active / winfo_rootx…），
    调用处不用改写法。菜单定位用的 winfo_rootx() 会返回该按钮在屏幕上的实际位置。
    """

    def __init__(self, master, height=30, gap=4, padx=14, bg=None):
        self._bg = bg or master.cget("bg")
        super().__init__(master, height=height, bg=self._bg,
                         highlightthickness=0, bd=0)
        self._h = height
        self._gap = gap
        self._padx = padx
        self._buttons = []
        self._hover = None
        self._width = 0
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", self._leave)
        self.bind("<Button-1>", self._click)

    # ---------- 增删 ----------
    def add(self, text, command=None, kind="ghost", width=None, name=None):
        btn = _BarButton(self, text, command, kind, width, self._padx)
        self._buttons.append(btn)
        if name:
            setattr(self, name, btn)
        self._relayout()
        return btn

    def _measure(self, btn):
        if btn.fixed_width:
            return btn.fixed_width
        try:
            return max(58, btn_font().measure(btn.label) + self._padx * 2)
        except Exception:
            return max(58, len(btn.label) * 12 + self._padx * 2)

    def _relayout(self):
        x = 0
        for btn in self._buttons:
            w = self._measure(btn)
            btn._x, btn._w = x, w
            x += w + self._gap
        self._width = max(1, x - self._gap if self._buttons else 1)
        self.configure(width=self._width)
        self._paint()

    def _colors(self, btn):
        if not btn.active:
            return THEME["panel"], THEME["muted"], THEME["border"]
        hover = self._hover is btn
        if btn.kind == "primary":
            bg = THEME["accent_hover"] if hover else THEME["accent"]
            return bg, THEME["bg"], bg
        if btn.kind == "success":
            bg = "#b3e08a" if hover else THEME["green"]
            return bg, THEME["bg"], bg
        if btn.kind == "danger":
            bg = "#ffa0b2" if hover else THEME["red"]
            return bg, THEME["bg"], bg
        return (THEME["hover"] if hover else THEME["panel_alt"]), THEME["fg"], THEME["border"]

    def _paint(self):
        self.delete("all")
        for btn in self._buttons:
            if not btn._w:
                continue
            fill, fg, outline = self._colors(btn)
            round_rect(self, btn._x + 1, 1, btn._x + btn._w - 1, self._h - 1, 6,
                       fill=fill, outline=outline)
            self.create_text(btn._x + btn._w // 2, self._h // 2, text=btn.label,
                             fill=fg, font=btn_font())

    def _hit(self, x):
        for btn in self._buttons:
            if btn._w and btn._x <= x <= btn._x + btn._w:
                return btn
        return None

    def _motion(self, e):
        btn = self._hit(e.x) if e.y <= self._h else None
        if btn is not self._hover:
            self._hover = btn
            self._paint()
            self.configure(cursor="hand2" if btn and btn.active else "")

    def _leave(self, _e=None):
        if self._hover is not None:
            self._hover = None
            self._paint()

    def _click(self, e):
        btn = self._hit(e.x)
        if btn and btn.active and btn.command:
            try:
                btn.command()
            except Exception:
                pass

    def retranslate(self):
        for btn in self._buttons:
            btn.retranslate()
        self._relayout()


class _BarButton(object):
    """ButtonBar 里的一个按钮：只存状态，绘制由 ButtonBar 负责。"""

    def __init__(self, bar, text, command=None, kind="ghost", width=None, padx=14):
        self.bar = bar
        self._source_label = text
        self.label = tr(text)
        self.command = command
        self.kind = kind
        self.fixed_width = width
        self.padx = padx
        self.active = True
        self._x = 0
        self._w = 0

    # —— 与 FlatButton 对齐的接口 ——
    def set_text(self, text, translate=True):
        self._source_label = text
        self.label = tr(text) if translate else text
        self.bar._relayout()

    def retranslate(self):
        self.set_text(self._source_label)

    def set_active(self, flag):
        self.active = bool(flag)
        self.bar._paint()

    def configure(self, **kw):
        if "text" in kw:
            self.set_text(kw["text"], translate=False)
        if "state" in kw:
            self.set_active(kw["state"] != "disabled")

    config = configure

    def winfo_rootx(self):
        return self.bar.winfo_rootx() + self._x

    def winfo_rooty(self):
        return self.bar.winfo_rooty()

    def winfo_height(self):
        return self.bar.winfo_height() or self.bar._h

    def winfo_width(self):
        return self._w

class TabStrip(tk.Canvas):
    """自绘编辑器标签栏：活动标签顶部 accent 线、未保存圆点、关闭按钮、横向滚动。"""

    HEIGHT = 38
    CLOSE_ZONE = 22

    def __init__(self, master, app, group="main"):
        super().__init__(master, bg=THEME["titlebar"], height=self.HEIGHT,
                         highlightthickness=0, bd=0)
        self.app = app
        self.group = group
        self._font = tkfont.Font(family=app.mono, size=10)
        self._font_bold = tkfont.Font(family=app.mono, size=10, weight="bold")
        self._hover = None
        self._offset = 0
        self._hit = []
        self._new_btn = (0, 0, 0, 0)
        self._drag_pane = None
        self._drag_x = 0
        self.bind("<Button-1>", self._click)
        self.bind("<B1-Motion>", self._drag_motion)
        self.bind("<ButtonRelease-1>", self._drag_end)
        self.bind("<Button-2>", self._middle)
        self.bind("<Button-3>", self._menu)
        self.bind("<MouseWheel>", self._wheel)
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", lambda e: self._set_hover(None))
        self.bind("<Configure>", lambda e: _debounced(self, "_cfg_job", 60, self.redraw))

    def _set_hover(self, pane):
        if self._hover is not pane:
            self._hover = pane
            self.redraw()

    def _tab_width(self, pane):
        return self._font.measure(pane.tab_title) + 66

    def redraw(self):
        self.delete("all")
        w = max(self.winfo_width(), 10)
        h = self.HEIGHT
        self.create_rectangle(0, 0, w, h, fill=THEME["titlebar"], width=0)
        self.create_line(0, h - 1, w, h - 1, fill=THEME["border"])
        x = 8 - self._offset
        self._hit = []
        for pane in self.app.group_panes(self.group):
            tw = self._tab_width(pane)
            if x + tw < 0 or x > w:
                x += tw
                continue
            active = pane is self.app.active_pane and pane.group == self.group
            if active:
                self.create_rectangle(x, 0, x + tw, h - 1, fill=THEME["tab_active"], width=0)
                self.create_rectangle(x, 0, x + tw, 2, fill=THEME["accent"], width=0)
            else:
                fill = THEME["hover_soft"] if pane is self._hover else THEME["tab_inactive"]
                self.create_rectangle(x, 0, x + tw, h - 1, fill=fill, width=0)
                self.create_line(x + tw, 0, x + tw, h - 1, fill=THEME["border_soft"])
            tx = x + 14
            if pane._dirty:
                self.create_oval(tx - 3, h // 2 - 3, tx + 3, h // 2 + 3,
                                 fill=THEME["orange"], width=0)
                tx += 11
            self.create_text(tx, h // 2, text=pane.tab_title, anchor="w",
                             fill=THEME["fg_bright"] if active else THEME["muted"],
                             font=self._font_bold if active else self._font)
            close_fg = THEME["fg"] if (active or pane is self._hover) else THEME["muted_dim"]
            cx = x + tw - 14
            self.create_line(cx - 4, h // 2 - 4, cx + 4, h // 2 + 4, fill=close_fg)
            self.create_line(cx + 4, h // 2 - 4, cx - 4, h // 2 + 4, fill=close_fg)
            self._hit.append((pane, x, x + tw, cx))
            x += tw
        # 新建按钮
        if x + 26 < w - 10:
            self.create_rectangle(x + 2, h // 2 - 8, x + 22, h // 2 + 8,
                                  fill=THEME["tab_inactive"], outline=THEME["border_soft"])
            self.create_text(x + 12, h // 2, text="+", fill=THEME["muted"],
                             font=("Consolas", 11, "bold"))
            self._new_btn = (x + 2, h // 2 - 8, x + 22, h // 2 + 8)
        else:
            self._new_btn = (0, 0, 0, 0)
        # 右侧：当前文件目录（淡色）
        pane = self.app.active_pane
        if pane is not None and pane.path:
            rel = rel_quiet(pane.path, ROOT_DIR)
            if len(rel) > 42:
                rel = "…" + rel[-41:]
            self.create_text(w - 12, h // 2, text=rel, anchor="e",
                             fill=THEME["muted_dim"], font=(self.app.mono, 8))

    def _click(self, e):
        for pane, x1, x2, cx in self._hit:
            if x1 <= e.x < x2:
                if abs(e.x - cx) <= 9:
                    self.app.close_pane(pane)
                else:
                    self.app.select_pane(pane)
                    self._drag_pane = pane
                    self._drag_x = e.x
                return
        bx1, by1, bx2, by2 = self._new_btn
        if bx1 <= e.x <= bx2 and by1 <= e.y <= by2:
            self.app.open_new_tab(group=self.group)
            return
        self.app.select_pane(None)

    def _drag_motion(self, e):
        if not self._drag_pane:
            return
        if abs(e.x - self._drag_x) < 18:
            return
        target = None
        for pane, x1, x2, cx in self._hit:
            if x1 <= e.x < x2 and pane.group == self.group:
                target = pane
                break
        if target and target is not self._drag_pane:
            try:
                self.app.panes.remove(self._drag_pane)
                self.app.panes.insert(self.app.panes.index(target), self._drag_pane)
                self.redraw()
            except ValueError:
                pass
        self._drag_x = e.x

    def _drag_end(self, e):
        self._drag_pane = None

    def _middle(self, e):
        for pane, x1, x2, cx in self._hit:
            if x1 <= e.x < x2:
                self.app.close_pane(pane)
                return

    def _menu(self, e):
        target = None
        for pane, x1, x2, cx in self._hit:
            if x1 <= e.x < x2:
                target = pane
                break
        if target is None:
            return
        self.app.select_pane(target)
        menu = tk.Menu(self, tearoff=0, bg=THEME["panel"], fg=THEME["fg"],
                       activebackground=THEME["accent_soft"], activeforeground=THEME["fg_bright"])
        menu.add_command(label="左移标签", command=lambda: self.app._move_tab(-1))
        menu.add_command(label="右移标签", command=lambda: self.app._move_tab(1))
        menu.add_separator()
        menu.add_command(label="复制文件路径", command=lambda: self.app._copy_pane_path(target))
        menu.add_command(label="在资源管理器打开",
                         command=lambda: self.app._reveal_path(target.path) if target.path else None)
        menu.add_separator()
        menu.add_command(label="关闭右侧标签",
                         command=lambda: self.app._close_tabs_right(target))
        menu.add_command(label="关闭其他标签",
                         command=lambda: [self.app.close_pane(p) for p in list(self.app.group_panes(self.group)) if p is not target])
        menu.add_command(label="关闭全部标签",
                         command=lambda: [self.app.close_pane(p) for p in list(self.app.group_panes(self.group))])
        try:
            menu.tk_popup(e.x_root, e.y_root)
        finally:
            menu.grab_release()

    def _motion(self, e):
        hover = None
        for pane, x1, x2, cx in self._hit:
            if x1 <= e.x < x2:
                hover = pane
                break
        self._set_hover(hover)

    def _wheel(self, e):
        total = sum(self._tab_width(p) for p in self.app.group_panes(self.group)) + 60
        room = max(0, total - self.winfo_width())
        self._offset = max(0, min(room, self._offset - int(e.delta / 120) * 40))
        self.redraw()

class ActivityBar(tk.Canvas):
    """VS Code 式活动栏：自绘矢量图标 + 选中左侧 accent 竖条。"""

    WIDTH = 46
    ITEM_H = 46

    def __init__(self, master, app, items):
        super().__init__(master, bg=THEME["activity"], width=self.WIDTH,
                         highlightthickness=0, bd=0)
        self.app = app
        self.items = items          # [(key, tooltip, command)]
        self.active = items[0][0]
        self._hover = None
        self._tip = None
        self.bind("<Button-1>", self._click)
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", lambda e: self._leave_all())
        self.bind("<Configure>", lambda e: _debounced(self, "_cfg_job", 60, self.redraw))

    def index_of(self, y):
        y0 = 14
        i = int((y - y0) // self.ITEM_H)
        if 0 <= i < len(self.items):
            return i
        return None

    def set_active(self, key):
        self.active = key
        self.redraw()

    def redraw(self):
        self.delete("all")
        h = max(self.winfo_height(), 10)
        self.create_rectangle(0, 0, self.WIDTH, h, fill=THEME["activity"], width=0)
        self.create_line(self.WIDTH - 1, 0, self.WIDTH - 1, h, fill=THEME["border_soft"])
        self._zones = []
        for i, (key, tip, _cmd) in enumerate(self.items):
            cy = 14 + i * self.ITEM_H + self.ITEM_H // 2
            active = key == self.active
            if active:
                self.create_rectangle(0, cy - 14, 3, cy + 14, fill=THEME["accent"], width=0)
            color = THEME["accent"] if active else "#8b95a7"
            if key == self._hover:
                color = THEME["fg"]
            self._draw_icon(key, self.WIDTH // 2, cy, color, active)
            self._zones.append((key, cy - self.ITEM_H // 2, cy + self.ITEM_H // 2))

    def _draw_icon(self, key, cx, cy, color, active):
        c = self
        if key == "explorer":
            for i, lw in enumerate((16, 12, 12)):
                y = cy - 6 + i * 6
                c.create_line(cx - 8, y, cx - 8 + lw, y, fill=color, width=2)
            c.create_rectangle(cx - 9, cy - 8, cx - 5, cy - 4, fill=color, width=0)
        elif key == "search":
            c.create_oval(cx - 9, cy - 9, cx + 3, cy + 3, outline=color, width=2)
            c.create_line(cx + 3, cy + 3, cx + 9, cy + 9, fill=color, width=2)
        elif key == "run":
            c.create_polygon(cx - 7, cy - 9, cx + 9, cy, cx - 7, cy + 9,
                             fill=color, outline=color)
        elif key == "memory":
            c.create_oval(cx - 9, cy - 9, cx + 9, cy + 9, outline=color, width=2)
            c.create_oval(cx - 3, cy - 3, cx + 3, cy + 3, fill=color, width=0)
        elif key == "palette":
            for i in range(3):
                y = cy - 6 + i * 6
                c.create_line(cx - 9, y, cx + 9, y, fill=color, width=2)
                c.create_oval(cx + (6 if i == 0 else -2), y - 2,
                              cx + (10 if i == 0 else 2), y + 2, fill=color, width=0)

    def _click(self, e):
        i = self.index_of(e.y)
        if i is None:
            return
        key, _tip, cmd = self.items[i]
        self.set_active(key)
        try:
            cmd()
        except Exception:
            pass

    def _motion(self, e):
        i = self.index_of(e.y)
        key = self.items[i][0] if i is not None else None
        if key != self._hover:
            self._hover = key
            self.redraw()

    def _leave_all(self):
        if self._hover is not None:
            self._hover = None
            self.redraw()

class Minimap(tk.Canvas):
    """编辑器右侧代码缩略图：按行抽象绘制 + 视口指示框，点击/拖动定位。"""

    WIDTH = 74
    PAD = 6

    def __init__(self, master, pane, width=WIDTH):
        super().__init__(master, bg=THEME["minimap"], width=width,
                         highlightthickness=0, bd=0)
        self.pane = pane
        self._dragging = False
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", lambda e: setattr(self, "_dragging", False))
        self._map_job = None
        self._map_key = None
        self._lines_key = None
        self._lines_cache = None
        self._view_item = None
        self._view_geom = None
        self.bind("<Configure>", self._on_configure)

    def _on_configure(self, e=None):
        """尺寸变化防抖：拖动窗口时会连发几十次 Configure，合并成一次重画。"""
        if self._map_job:
            try:
                self.after_cancel(self._map_job)
            except Exception:
                pass
        self._map_job = self.after(120, self.redraw_map)

    def _lines(self):
        """取全文行：按「末行索引」缓存，滚动/重绘时不再整篇 get + split。

        缩略图只在文档内容或行数变化时真正需要重取，纯滚动、窗口改尺寸都命中缓存。
        """
        try:
            end = self.pane.text.index("end-1c")
        except Exception:
            return []
        if end == self._lines_key and self._lines_cache is not None:
            return self._lines_cache
        try:
            lines = self.pane.text.get("1.0", "end-1c").split("\n")
        except Exception:
            return []
        self._lines_key = end
        self._lines_cache = lines
        return lines

    def redraw_map(self, force=False):
        self._map_job = None
        try:
            h = max(self.winfo_height(), 10)
            w = max(self.winfo_width(), 10)
            end = self.pane.text.index("end-1c")
        except Exception:
            return
        key = (w, h, end)
        if not force and key == self._map_key:
            return
        self._map_key = key
        self.delete("all")
        self._view_item = None
        self._view_geom = None
        self.create_line(0, 0, 0, h, fill=THEME["border_soft"])
        lines = self._lines()
        if not lines:
            return
        n = len(lines)
        if getattr(self.pane, "_large_file", False):
            lines = lines[::max(1, n // 600)][:600]
        step = (h - self.PAD * 2) / max(1, len(lines))
        self._n = n
        self._step = step
        text_w = w - 10
        max_chars = 78.0
        k = text_w / max_chars
        # 行高不足 1.2px 时隔行取样：图元数从 1400 降到几百，视觉几乎无差
        skip = 1
        if step < 1.2:
            skip = max(1, int(1.2 / max(step, 0.01)))
        for i, line in enumerate(lines[:1400]):
            if skip > 1 and i % skip:
                continue
            s = line.rstrip()
            if not s.strip():
                continue
            y = self.PAD + i * step
            stripped = s.lstrip()
            if stripped.startswith("#") or stripped.startswith("//") or stripped.startswith("/*"):
                color = THEME["muted_dim"]
            elif stripped.split(" ")[0] in FLOW_WORDS:
                color = THEME["minimap_kw"]
            else:
                color = THEME["minimap_line"]
            indent = (len(s) - len(stripped)) * k
            length = min(len(stripped) * k, text_w - indent)
            if length < 1.5:
                length = 1.5
            self.create_rectangle(6 + indent, y, 6 + indent + length, y + 1.6,
                                  fill=color, width=0)
        self.redraw_view()

    def redraw_view(self):
        """视口指示框：只移动同一个图元，不再每次 delete+create。"""
        h = max(self.winfo_height(), 10)
        w = max(self.winfo_width(), 10)
        try:
            first, last = self.pane.text.yview()
        except Exception:
            return
        if last - first >= 0.999:
            if self._view_item is not None:
                try:
                    self.delete(self._view_item)
                except Exception:
                    pass
                self._view_item = None
                self._view_geom = None
            return
        y1 = self.PAD + first * (h - self.PAD * 2)
        y2 = self.PAD + last * (h - self.PAD * 2)
        geom = (w, y1, y2)
        if self._view_item is not None and geom == self._view_geom:
            return
        if self._view_item is None:
            self._view_item = self.create_rectangle(2, y1, w - 2, y2, fill=THEME["accent_dim"],
                                                    stipple="gray25",
                                                    outline=THEME["minimap_view"], width=1,
                                                    tags="view")
        else:
            self.coords(self._view_item, 2, y1, w - 2, y2)
        self._view_geom = geom

    def _seek(self, y):
        h = max(self.winfo_height(), 10)
        frac = (y - self.PAD) / max(1, (h - self.PAD * 2))
        self.pane.text.yview_moveto(max(0.0, min(1.0, frac)))

    def _press(self, e):
        self._dragging = True
        self._seek(e.y)

    def _drag(self, e):
        if self._dragging:
            self._seek(e.y)

class MiniScrollbar(tk.Canvas):
    """无箭头自绘滚动条：细轨道 + 圆角滑块，拖动定位。"""

    def __init__(self, master, command, width=11, bg=None):
        super().__init__(master, width=width, bg=bg or THEME["editor"],
                         highlightthickness=0, bd=0)
        self.command = command
        self._first, self._last = 0.0, 1.0
        self._drag = None
        self._hover = False
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag_move)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<Configure>", lambda e: _debounced(self, "_cfg_job", 60, self.redraw))

    def _set_hover(self, flag):
        self._hover = flag
        self.redraw()

    def set(self, first, last):
        self._first, self._last = float(first), float(last)
        self.redraw()

    def redraw(self):
        self.delete("all")
        h = max(self.winfo_height(), 10)
        w = max(self.winfo_width(), 11)
        self.create_rectangle(0, 0, w, h, fill=THEME["editor"], width=0)
        span = self._last - self._first
        if span >= 0.999:
            self.create_rectangle(w // 2 - 1, 0, w // 2 + 1, h,
                                  fill=THEME["border_soft"], width=0)
            return
        y1 = int(self._first * h)
        y2 = int(self._last * h)
        if y2 - y1 < 22:
            y2 = y1 + 22
        thumb = "#3c4a63" if self._hover else "#2f3b4d"
        round_rect(self, 3, y1 + 1, w - 3, min(y2, h - 1), 4, fill=thumb, outline="")

    def _press(self, e):
        h = max(self.winfo_height(), 10)
        y1 = self._first * h
        y2 = self._last * h
        if y1 <= e.y <= y2:
            self._drag = e.y - y1
        else:
            span = self._last - self._first
            frac = max(0.0, min(1.0, e.y / h - span / 2))
            self.command("moveto", frac)

    def _drag_move(self, e):
        if self._drag is None:
            return
        h = max(self.winfo_height(), 10)
        frac = max(0.0, min(1.0, (e.y - self._drag) / h))
        self.command("moveto", frac)

    def _release(self, e=None):
        self._drag = None
