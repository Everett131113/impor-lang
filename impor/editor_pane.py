# -*- coding: utf-8 -*-
"""Impor 编辑器拆分模块（3.6.7）。运行期共享 editor 模块全局名。"""
import os
import sys
import re
import json
import time
import math
import random
import shutil
import subprocess
import threading
import queue
import webbrowser
import difflib
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .editor_theme import THEME, DARK_THEME, LIGHT_THEME, HIGH_CONTRAST_THEME
from .editor_widgets import round_rect, FlatButton, TabStrip, ActivityBar, Minimap, MiniScrollbar
# 高亮 / 补全要认「视觉关键字」（硬关键字 + 有语义的软关键字，如 have）。
# 显式 import，别依赖 editor.py 末尾往本模块 __dict__ 里注命名空间的桥接：
# 那样单用 editor_pane 时 KEYWORDS 是 NameError。
from .lexer import HIGHLIGHT_KEYWORDS

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 高亮用的词法正则预编译：原来每命中一个数字/标识符/运算符都要 re.match 现查
# 缓存，8k 行文件一次全量高亮要查上千次。match(text, pos) 直接定位，避免切片。
_RE_NUMBER = re.compile(r"[0-9][0-9_]*(\.[0-9_]+)?([eE][+-]?[0-9]+)?")
_RE_IDENT = re.compile(r"[A-Za-z0-9_\u4e00-\u9fff]+")
_RE_OPER = re.compile(r"[+\-*/%<>=!?:&|^~]+")

# 语法高亮涉及的全部 tag（去标时统一遍历，见 highlight）
_HL_TAGS = ("kw", "kw2", "builtin", "string", "num", "comment", "doc", "func", "cls", "decl", "op",
            "sem", "sem_var", "sem_param", "sem_field", "sem_module", "br0", "br1", "br2", "br3")


def _lex_line(line, ln, state, sem_pos, sem_map, semantic_on, spans, nbr):
    """切一行词，区间写进 spans；返回跨行状态 (括号深度, 块注释中, 三引号中)。

    逐行独立成函数，是为了让 highlight 能按行缓存结果：只有内容或跨行状态
    真的变了的行才重新切词、重新打标，打字时通常只有光标所在那 1 行。
    """
    bdepth, in_block_comment, in_triple = state

    def _mark(tag, a, b):
        lst = spans.get(tag)
        if lst is None:
            spans[tag] = [a, b]
        else:
            lst.append(a)
            lst.append(b)

    pfx = "%d." % ln
    i, n = 0, len(line)
    prev_word = ""
    while i < n:
        if in_block_comment:
            j = line.find("*/", i)
            if j < 0:
                _mark("comment", pfx + str(i), f"{ln}.end")
                break
            _mark("comment", pfx + str(i), pfx + str(j + 2))
            i, in_block_comment = j + 2, False
            continue
        if in_triple:
            j = line.find(in_triple, i)
            if j < 0:
                _mark("string", pfx + str(i), f"{ln}.end")
                break
            _mark("string", pfx + str(i), pfx + str(j + 3))
            i, in_triple = j + 3, None
            continue
        ch = line[i]
        if ch == "#" or line.startswith("//", i):
            # v3.5：整行 ## 文档注释用独立颜色（与普通注释区分）
            if line.startswith("##", i) and not line[:i].strip():
                _mark("doc", pfx + str(i), f"{ln}.end")
            else:
                _mark("comment", pfx + str(i), f"{ln}.end")
            break
        if line.startswith("/*", i):
            j = line.find("*/", i + 2)
            if j < 0:
                _mark("comment", pfx + str(i), f"{ln}.end")
                in_block_comment = True
                break
            _mark("comment", pfx + str(i), pfx + str(j + 2))
            i = j + 2
            continue
        if line.startswith('"""', i) or line.startswith("'''", i):
            q = line[i:i + 3]
            j = line.find(q, i + 3)
            if j < 0:
                _mark("string", pfx + str(i), f"{ln}.end")
                in_triple = q
                break
            _mark("string", pfx + str(i), pfx + str(j + 3))
            i = j + 3
            continue
        if ch in ('"', "'"):
            j = i + 1
            while j < n:
                if line[j] == "\\":
                    j += 2
                    continue
                if line[j] == ch:
                    j += 1
                    break
                j += 1
            _mark("string", pfx + str(i), pfx + str(j))
            i = j
            continue
        if ch.isdigit():
            m = _RE_NUMBER.match(line, i)
            j = m.end()
            _mark("num", pfx + str(i), pfx + str(j))
            i = j
            continue
        if ch.isalpha() or ch == "_" or "\u4e00" <= ch <= "\u9fff":
            m = _RE_IDENT.match(line, i)
            word = m.group(0)
            j = i + len(word)
            if word in HIGHLIGHT_KEYWORDS or word == "struct":
                _mark("kw2" if word in FLOW_WORDS else "kw", pfx + str(i), pfx + str(j))
            elif word in BUILTIN_NAMES:
                _mark("builtin", pfx + str(i), pfx + str(j))
            elif semantic_on and (ln, i) in sem_pos:
                kind = sem_pos[(ln, i)]
                tag = {"var": "sem_var", "param": "sem_param", "module": "sem_module",
                       "func": "func", "class": "cls", "struct": "cls",
                       "exception": "cls", "for": "sem_var"}.get(kind, "sem")
                _mark(tag, pfx + str(i), pfx + str(j))
            elif semantic_on and word in sem_map:
                kind = sem_map[word][0]
                tag = {"var": "sem_var", "param": "sem_param", "module": "sem_module",
                       "func": "func", "class": "cls", "struct": "cls"}.get(kind, "sem")
                _mark(tag, pfx + str(i), pfx + str(j))
            elif semantic_on and word in ("true", "false", "null", "nil", "self", "this", "super"):
                _mark("sem", pfx + str(i), pfx + str(j))
            elif semantic_on and i > 0 and line[i - 1] == "." and line[j:j + 1] != "(":
                _mark("sem_field", pfx + str(i), pfx + str(j))
            elif line[j:j + 1] == "(":
                _mark("func", pfx + str(i), pfx + str(j))
            elif prev_word in ("class", "exception", "struct"):
                _mark("cls", pfx + str(i), pfx + str(j))
            elif prev_word in ("var", "set", "const", "let"):
                _mark("decl", pfx + str(i), pfx + str(j))
            prev_word = word
            i = j
            continue
        if ch in "([{":
            _mark("br%d" % (bdepth % nbr), pfx + str(i), pfx + str(i + 1))
            bdepth += 1
            i += 1
            continue
        if ch in ")]}":
            bdepth = max(0, bdepth - 1)
            _mark("br%d" % (bdepth % nbr), pfx + str(i), pfx + str(i + 1))
            i += 1
            continue
        m = _RE_OPER.match(line, i)
        if m:
            j = m.end()          # 注意：m.end() 已是行内绝对下标，不能再加 i
            _mark("op", pfx + str(i), pfx + str(j))
            i = j
            continue
        i += 1
    return (bdepth, in_block_comment, in_triple)

class EditorPane(tk.Frame):
    def __init__(self, master, app, path=None, content=""):
        super().__init__(master, bg=THEME["editor"])
        self.app = app
        self.path = path
        self._dirty = False
        self._hl_job = None
        self._diag_job = None
        self._diag_gen = 0
        self._diag_queue = queue.Queue()
        self._diag_thread = None
        self._diag_poll_job = None
        self._problem_marks = []
        self._lint_offset = 0
        self._lint_payload = None
        self._suspend = False
        self._bdepth = 0
        self._mm_job = None
        self._pop = None
        self._pop_items = []
        self.breakpoints = set()
        self.bp_conditions = {}
        self.bp_logs = {}
        self.bp_hits = {}
        self.bp_min_hits = {}
        self._hint = None
        self._exec_line = None
        self.tab_title = os.path.basename(path) if path else "未命名"
        self._folded = set()
        self._fold_ranges = {}
        self._folds_dirty = True
        self._folds_job = None
        self._fold_tags_live = False
        self._sem_map = {}
        self._bc_text = ""
        self._bc_items = []
        self._rect_anchor = None
        self._last_occ = None
        self._large_file = False
        self._encoding = "UTF-8"
        self._newline = "LF"
        self._bom = False
        self._ends_nl = True
        self._diff_undo = []

        self.breadcrumb = tk.Label(self, text="", bg=THEME["editor"], fg=THEME["muted"],
                                   anchor="w", padx=2, cursor="hand2",
                                   font=("Microsoft YaHei UI", 8))
        self.breadcrumb.pack(side=tk.TOP, fill=tk.X, padx=(72, 14), pady=(2, 1))
        self.breadcrumb.bind("<Button-1>", self._breadcrumb_click)
        self.sticky_scope = tk.Label(self, text="", bg=THEME["editor"], fg=THEME["accent"],
                                      anchor="w", padx=2,
                                      font=("Microsoft YaHei UI", 7, "bold"))
        self.sticky_scope.pack(side=tk.TOP, fill=tk.X, padx=(72, 14))

        self.lineno = tk.Canvas(self, width=92 if getattr(app, "inlay_hints", True) else 62,
                                bg=THEME["editor_gutter"], highlightthickness=0)
        self.lineno.pack(side=tk.LEFT, fill=tk.Y)

        self.text = tk.Text(
            self, wrap="word" if getattr(app, "word_wrap", False) else "none",
            undo=True, bg=THEME["editor"], fg=THEME["fg"],
            insertbackground=THEME["accent"], insertwidth=2,
            selectbackground=THEME["selection"], selectforeground="#ffffff",
            font=(app.mono, app.font_size), relief="flat", bd=0,
            padx=12, pady=8, tabs="4c", autoseparators=True, maxundo=-1,
            spacing1=2, spacing2=1, spacing3=2,
        )
        self.scroll = MiniScrollbar(self, self.text.yview, width=11)
        self.text.configure(yscrollcommand=self._on_yscroll)
        self.text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.minimap = Minimap(self, self)
        self.minimap.pack(side=tk.RIGHT, fill=tk.Y)
        if not getattr(app, "show_minimap", True):
            self.minimap.pack_forget()
        self.scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self._configure_tags()
        self._bind_events()
        self._mc_marks = []
        self._key_line_state = None
        self._key_job = None
        self._key_ui_job = None
        self._status_job = None
        self._outline_job = None
        self._bracket_job = None
        self._completion_job = None
        self._sem_dirty = False
        self._sem_job = None
        self._sem_pos_cache = {}
        self._sem_cache_key = None
        self._sem_map_cache = {}
        self._sem_map_key = None
        self._sem_map = {}
        self._sem_pos = {}
        self._sem_ver = 0
        self._lex_cache = {}      # 行号 → (文本, 语义版本, 起始状态, 结束状态, 区间)
        # 输入时不再自动弹补全（打 p 弹 print）；保留 Ctrl+Space 手动补全。
        self.auto_complete = False
        self._param_job = None
        self._breadcrumb_job = None
        self._sync_job = None
        self._curline_no = None
        self._curline_tag = None
        self._scrolling = False
        self._scroll_end_job = None
        self._ln_map = {}
        self._ln_deco = None
        self._ln_span = None
        self._ln_cur_items = []
        self._map_lines_key = None
        self._map_lines_cache = None
        self.text.insert("1.0", content)
        self.text.edit_reset()
        self.text.edit_modified(False)
        # 5.17.3：首帧优先。大文档先把纯文本交给 Tk 画出来（这一步 Tk 只处理可见行），
        # 行号和语法着色排到首帧之后——用户先看到内容，再看到颜色。
        big_doc = len(content) > 120_000 or content.count("\n") > 1200
        if big_doc:
            # after(1) 而不是 after_idle：idle 会在首帧重绘之前就执行，等于没延后
            self.after(1, self.redraw_lineno)
            self.after(1, self.highlight)
        else:
            self.after(50, self.highlight)
            self.redraw_lineno()

    # ---------- 标签 ----------
    def _configure_tags(self):
        mono = self.app.mono
        size = self.app.font_size
        t = self.text
        t.tag_config("kw", foreground=THEME["orange"])
        t.tag_config("kw2", foreground=THEME["cyan"])
        t.tag_config("builtin", foreground=THEME["cyan"])
        t.tag_config("string", foreground=THEME["green"])
        t.tag_config("num", foreground=THEME["orange"])
        t.tag_config("comment", foreground=THEME["comment"], font=(mono, size, "italic"))
        t.tag_config("doc", foreground=THEME["doc"], font=(mono, size, "italic"))
        t.tag_config("func", foreground=THEME["accent"])
        t.tag_config("cls", foreground=THEME["yellow"])
        t.tag_config("decl", foreground=THEME["fg"])
        t.tag_config("op", foreground=THEME["muted"])
        t.tag_config("sem", foreground=THEME["cyan"], font=(mono, size, "bold"))
        t.tag_config("sem_var", foreground=THEME["sem_var"])
        t.tag_config("sem_param", foreground=THEME["sem_param"])
        t.tag_config("sem_field", foreground=THEME["sem_field"])
        t.tag_config("sem_module", foreground=THEME["sem_module"])
        for i, color in enumerate(BRACKET_COLORS):
            t.tag_config("br%d" % i, foreground=color)
        t.tag_config("curline", background=THEME["curline"])
        t.tag_config("bracket", background=THEME["bracket"])
        t.tag_config("search", background=THEME["search"])
        t.tag_config("fold", elide=True)
        t.tag_raise("kw")
        t.tag_raise("kw2")
        t.tag_raise("builtin")
        t.tag_raise("string")
        t.tag_raise("num")
        t.tag_raise("comment")
        t.tag_raise("doc")
        t.tag_raise("func")
        t.tag_raise("cls")
        t.tag_raise("sem")
        t.tag_raise("sem_var")
        t.tag_raise("sem_param")
        t.tag_raise("sem_field")
        t.tag_raise("sem_module")
        for i in range(len(BRACKET_COLORS)):
            t.tag_raise("br%d" % i)
        t.tag_raise("bracket")
        t.tag_lower("curline")

    def _bind_events(self):
        t = self.text
        t.bind("<<Modified>>", self._on_modified)
        t.bind("<KeyRelease>", self._on_key)
        t.bind("<ButtonRelease-1>", self._on_key)
        t.bind("<Return>", self._auto_indent)
        t.bind("<Tab>", self._indent)
        t.bind("<Shift-Tab>", self._unindent)
        t.bind("<Control-a>", self._select_all)
        t.bind("<Control-d>", self.select_next_occurrence)
        t.bind("<Control-Shift-D>", self._duplicate_line)
        t.bind("<Alt-Shift-Button-1>", self._rect_start)
        t.bind("<Alt-Shift-B1-Motion>", self._rect_update)
        t.bind("<Alt-Shift-ButtonRelease-1>", lambda e: setattr(self, "_rect_anchor", None))
        t.bind("<Control-slash>", self._toggle_comment)
        t.bind("<Control-Key-/>", self._toggle_comment)
        t.bind("<Control-space>", lambda e: self._show_completion(manual=True))
        t.bind("<Control-Button-1>", self._goto_definition)
        t.bind("<Motion>", self._hover_motion)
        t.bind("<Leave>", lambda e: self._hide_hover())
        t.bind("<Escape>", lambda e: self._hide_completion())
        t.bind("<Alt-Button-1>", self._mc_add)
        t.bind("<KeyPress>", self._mc_type, add="+")
        t.bind("<BackSpace>", self._mc_backspace, add="+")
        t.bind("<KeyPress>", self._auto_pair, add="+")
        t.bind("<BackSpace>", self._smart_backspace, add="+")
        t.bind("<Home>", self._smart_home)
        t.bind("<Control-BackSpace>", self._delete_word_before)
        t.bind("<Control-Shift-K>", self._delete_lines)
        t.bind("<Alt-Up>", lambda e: self._move_lines(-1))
        t.bind("<Alt-Down>", lambda e: self._move_lines(1))
        self.lineno.bind("<Button-1>", self._gutter_click)
        self.lineno.bind("<Button-3>", self._gutter_cond)

    def _mc_add(self, e=None):
        idx = self.text.index(f"@{e.x},{e.y}")
        mark = "mc%d" % len(self._mc_marks)
        self.text.mark_set(mark, idx)
        self.text.mark_gravity(mark, "right")
        self._mc_marks.append(mark)
        self.text.tag_add("mcursor", idx, idx + "+1c")
        self.text.tag_config("mcursor", background=THEME["accent_soft"])
        self.text.insert("insert", "")
        self.text.mark_set("insert", idx)
        return "break"

    def _mc_clear(self):
        for m in self._mc_marks:
            self.text.mark_unset(m)
        self._mc_marks = []
        self.text.tag_remove("mcursor", "1.0", "end")
        self.app.toast("已清除多光标")

    def _mc_type(self, e=None):
        if not self._mc_marks or not e or not e.char or e.state & 0x4:
            return
        if ord(e.char) < 32:
            return
        ch = e.char
        self.after_idle(lambda: self._mc_mirror(ch))

    def _mc_mirror(self, ch):
        for m in self._mc_marks:
            try:
                idx = self.text.index(m)
                self.text.insert(idx, ch)
            except Exception:
                continue

    def _mc_backspace(self, e=None):
        if not self._mc_marks:
            return
        for m in self._mc_marks:
            try:
                idx = self.text.index(m)
                self.text.delete(idx + "-1c", idx)
            except Exception:
                continue
        self.text.delete("insert-1c", "insert")
        return "break"

    def _select_all(self, e=None):
        self.text.tag_add("sel", "1.0", "end-1c")
        return "break"

    def _duplicate_line(self, e=None):
        line = self.text.get("insert linestart", "insert lineend")
        self.text.insert("insert lineend", "\n" + line)
        return "break"

    def _toggle_comment(self, e=None):
        """Ctrl+/：单行或多行注释/取消注释，保留原缩进。"""
        t = self.text
        try:
            a, b = t.index("sel.first"), t.index("sel.last")
        except tk.TclError:
            a = b = None
        if a:
            start = int(a.split(".")[0])
            end = int(b.split(".")[0])
            if b.endswith(".0") and end > start:
                end -= 1
        else:
            start = end = int(t.index("insert").split(".")[0])
        rows = [t.get(f"{ln}.0", f"{ln}.end") for ln in range(start, end + 1)]
        nonblank = [r for r in rows if r.strip()]
        if not nonblank:
            return "break"
        remove = all(r.lstrip().startswith("#") for r in nonblank)
        for ln in range(start, end + 1):
            content = t.get(f"{ln}.0", f"{ln}.end")
            if not content.strip():
                continue
            indent = len(content) - len(content.lstrip(" \t"))
            if remove:
                if content[indent:].startswith("#"):
                    stop = indent + 1
                    if content[stop:stop + 1] == " ":
                        stop += 1
                    t.delete(f"{ln}.{indent}", f"{ln}.{stop}")
            else:
                t.insert(f"{ln}.{indent}", "# ")
        if a:
            t.tag_remove("sel", "1.0", "end")
            try:
                t.tag_add("sel", f"{start}.0", f"{end}.end")
            except tk.TclError:
                pass
        return "break"

    def _on_yscroll(self, first, last):
        self.scroll.set(first, last)
        # 滚动降级：滚动期间只做最便宜的跟随，缩略图视口、行号整屏重画、
        # 可见区高亮补算都推到「停手 120ms」后一次性补齐。
        self._scrolling = True
        if getattr(self, "_scroll_end_job", None):
            try:
                self.after_cancel(self._scroll_end_job)
            except Exception:
                pass
        self._scroll_end_job = self.after(120, self._end_scroll)
        # 行号仍要跟着走（否则数字和正文错位），但合并到 40ms 一次；
        # redraw_lineno 命中「纯滚动」快路径时只做一次 canvas move，约 1ms。
        if getattr(self, "_ln_job", None):
            try:
                self.after_cancel(self._ln_job)
            except Exception:
                pass
        self._ln_job = self.after(40, self.redraw_lineno)
        try:
            total = int(self.text.index("end-1c").split(".")[0])
            # 滚动不改变文本，标签无需重打：只有可视区快要走出已着色区间时才补算
            if self._need_highlight_for_view():
                if getattr(self, "_vh_job", None):
                    try:
                        self.after_cancel(self._vh_job)
                    except Exception:
                        pass
                self._vh_job = self.after(150, self.highlight)
        except Exception:
            pass

    def _end_scroll(self):
        """滚动停手：补齐行号整屏与缩略图视口。"""
        self._scroll_end_job = None
        self._scrolling = False
        try:
            self.redraw_lineno()
        except Exception:
            pass
        try:
            self.minimap.redraw_view()
        except Exception:
            pass

    def _need_highlight_for_view(self):
        """可视区是否已超出上次高亮区间（留 30 行余量）。"""
        rng = getattr(self, "_hl_range", None)
        if rng is None:
            return True
        try:
            t = self.text
            top = int(t.index("@0,0").split(".")[0])
            bottom = int(t.index("@0,%d" % max(1, t.winfo_height())).split(".")[0])
        except Exception:
            return True
        return top < rng[0] + 30 or bottom > rng[1] - 30

    def _on_modified(self, e=None):
        if self._suspend:
            self._folds_dirty = True
            self.text.edit_modified(False)
            return
        if self.text.edit_modified():
            was_dirty = self._dirty
            self._dirty = True
            self.text.edit_modified(False)
            # 折叠结构只在停手后重算：打字热路径不做整篇缩进扫描
            self._folds_dirty = True
            self._schedule_folds()
            # 只有“未保存”状态第一次变化时才重画标签栏，后续按键不再碰 Canvas。
            if not was_dirty:
                self.app.mark_dirty(self)
            if self._hl_job:
                self.after_cancel(self._hl_job)
            self._hl_job = self.after(180, self.highlight)
            # 语义着色依赖整份符号索引；输入过程中先沿用上一帧结果，
            # 停下来后再重算一次，避免每个按键都把 UI 线程卡住。
            self._sem_dirty = True
            if self._sem_job:
                try:
                    self.after_cancel(self._sem_job)
                except Exception:
                    pass
            self._sem_job = self.after(900, self._refresh_semantic)
            self._schedule_diagnostics()
            if getattr(self.app, "split_pane", None):
                if self._sync_job:
                    try:
                        self.after_cancel(self._sync_job)
                    except Exception:
                        pass
                self._sync_job = self.after(150, self._flush_sync_live)

    def _flush_sync_live(self):
        self._sync_job = None
        try:
            self.app._sync_live(self)
        except Exception:
            pass

    def _on_key(self, e=None):
        """按键热路径：只做常数级标记，绘制/状态栏/大纲全部合并到一个 30ms 任务。"""
        try:
            line = int(self.text.index("insert").split(".")[0])
            total = int(self.text.index("end-1c").split(".")[0])
        except Exception:
            return
        state = (line, total)
        if state != getattr(self, "_key_line_state", None):
            self._key_line_state = state
        # 旧版一次按键要 cancel+after 四组定时器（行号/状态栏/括号/大纲），
        # 相当于每键 8 次 Tcl 往返；现在只维护一个合并任务。
        if self._key_job:
            try:
                self.after_cancel(self._key_job)
            except Exception:
                pass
        self._key_job = self.after(30, self._flush_key_all)

        keysym = getattr(e, "keysym", "") if e is not None else ""
        char = getattr(e, "char", "") if e is not None else ""
        if e is not None and getattr(self, "auto_complete", False) and (
                char.isalnum() or char in "_、" or keysym in ("BackSpace", "Delete")):
            if self._completion_job:
                try:
                    self.after_cancel(self._completion_job)
                except Exception:
                    pass
            self._completion_job = self.after(28, self._flush_completion)
        elif e is not None and char in "(,":
            if self._param_job:
                try:
                    self.after_cancel(self._param_job)
                except Exception:
                    pass
            self._param_job = self.after(20, self._flush_param_hint)

    def _flush_key_all(self):
        """按键合并任务：光标行高亮、行号、括号匹配、状态栏一次做完。"""
        self._key_job = None
        try:
            self._update_current_line()
        except Exception:
            pass
        try:
            self.redraw_lineno()
        except Exception:
            pass
        try:
            self._match_bracket()
        except Exception:
            pass
        try:
            self.app.update_status()
        except Exception:
            pass
        if self._outline_job is None:
            self._outline_job = self.after(400, self._flush_outline)

    def _flush_key_ui(self):
        self._key_ui_job = None
        try:
            self.redraw_lineno()
        except Exception:
            pass

    def _flush_status(self):
        self._status_job = None
        try:
            self.app.update_status()
        except Exception:
            pass

    def _flush_outline(self):
        self._outline_job = None
        try:
            self.app._refresh_outline()
        except Exception:
            pass

    def _flush_bracket(self):
        self._bracket_job = None
        try:
            self._match_bracket()
        except Exception:
            pass

    def _flush_completion(self):
        self._completion_job = None
        try:
            self._show_completion()
        except Exception:
            pass

    def _flush_param_hint(self):
        self._param_job = None
        try:
            self._show_param_hint()
        except Exception:
            pass


    def lint_now(self):
        """同步诊断：保存 / 显式检查时使用，并作废在途异步结果。"""
        if self._diag_job:
            try:
                self.after_cancel(self._diag_job)
            except Exception:
                pass
            self._diag_job = None
        self._diag_gen += 1
        raw = self.text.get("1.0", "end-1c")
        offset = 1 if raw.split("\n", 1)[0].startswith("important<<") else 0
        src = strip_header(raw)
        issues, error = self.app._collect_lint(src, self.path)
        self.app._apply_lint(self, src, issues, error, offset)

    def _schedule_diagnostics(self):
        if self._suspend or not getattr(self.app, "async_diagnostics", True):
            return
        if self._diag_job:
            try:
                self.after_cancel(self._diag_job)
            except Exception:
                pass
        self._diag_job = self.after(300, self._start_diagnostics)

    def _start_diagnostics(self):
        self._diag_job = None
        raw = self.text.get("1.0", "end-1c")
        offset = 1 if raw.split("\n", 1)[0].startswith("important<<") else 0
        src = strip_header(raw)
        self._diag_gen += 1
        gen = self._diag_gen
        path = self.path

        def worker():
            try:
                issues, error = self.app._collect_lint(src, path)
            except Exception as exc:
                issues, error = [], str(exc)
            self._diag_queue.put((gen, src, issues, error, offset))

        self._diag_thread = threading.Thread(target=worker, name="impor-diagnostics", daemon=True)
        self._diag_thread.start()
        self._poll_diagnostics()

    def _poll_diagnostics(self):
        if self._diag_poll_job:
            try:
                self.after_cancel(self._diag_poll_job)
            except Exception:
                pass
            self._diag_poll_job = None
        try:
            while True:
                gen, src, issues, error, offset = self._diag_queue.get_nowait()
                if gen != self._diag_gen:
                    continue
                if not self.winfo_exists():
                    continue
                self.app._apply_lint(self, src, issues, error, offset)
        except queue.Empty:
            pass
        except Exception:
            pass
        alive = self._diag_thread is not None and self._diag_thread.is_alive()
        if alive or not self._diag_queue.empty():
            try:
                self._diag_poll_job = self.after(150, self._poll_diagnostics)
            except Exception:
                self._diag_poll_job = None

    # ---------- 补全 / 参数提示 ----------
    def _word_before(self):
        line = self.text.get("insert linestart", "insert")
        m = re.search(r"([A-Za-z_][A-Za-z0-9_]*|[一-龥]+)$", line)
        return (m.group(1), len(m.group(1))) if m else ("", 0)

    def _symbols(self):
        names = set(BUILTIN_NAMES) | set(BUILTIN_DOCS) | set(HIGHLIGHT_KEYWORDS)
        src = self.text.get("1.0", "end-1c")
        for m in re.finditer(r"(?m)^\s*(?:func|def|class|var|const|let)\s+([A-Za-z_][A-Za-z0-9_]*|[一-龥]+)", src):
            names.add(m.group(1))
        for m in re.finditer(r"(?m)^\s*(?:func|def|class)\s+([A-Za-z_][A-Za-z0-9_]*|[一-龥]+)", src):
            names.add(m.group(1))
        for m in re.finditer(r"(?m)^\s*(?:from|import)\s+([A-Za-z_][A-Za-z0-9_.]*)", src):
            names.add(m.group(1).split(".")[-1])
        return names

    def _hide_completion(self):
        for attr in ("_pop", "_hint"):
            win = getattr(self, attr, None)
            if win is not None:
                try:
                    win.destroy()
                except Exception:
                    pass
                setattr(self, attr, None)
        return "break"

    def _popup(self, items, prefix, on_pick):
        self._hide_completion()
        if not items:
            return
        self._pop_items = items
        top = tk.Toplevel(self.text)
        top.overrideredirect(True)
        top.configure(bg=THEME["border"])
        lb = tk.Listbox(top, width=54, height=min(9, len(items)), bg=THEME["panel_alt"],
                        fg=THEME["fg"], selectbackground=THEME["accent_soft"],
                        selectforeground=THEME["fg_bright"], relief="flat", bd=0,
                        font=(self.app.mono, self.app.font_size), activestyle="none")
        lb.pack(padx=1, pady=1)
        for it in items:
            lb.insert(tk.END, it)
        lb.selection_set(0)
        bbox = self.text.bbox("insert") or (0, 0, 0, 20)
        top.geometry("+%d+%d" % (self.text.winfo_rootx() + bbox[0],
                                 self.text.winfo_rooty() + bbox[1] + bbox[3]))
        lb.bind("<ButtonRelease-1>", lambda e: on_pick(lb.get(tk.ACTIVE)))
        self._pop = top
        self._pop_box = lb
        self._pop_pick = on_pick
        self._pop_prefix = prefix

    def _show_completion(self, manual=False):
        word, n = self._word_before()
        line = self.text.get("insert linestart", "insert")
        member_names = []
        m = re.search(r"([A-Za-z_][\w\u4e00-\u9fff]*)\.\s*$", line)
        if m:
            try:
                ln = int(self.text.index("insert").split(".")[0])
                src = self.text.get("1.0", "end-1c")
                full_line = self.text.get("insert linestart", "insert lineend")
                if re.search(r"\.\s*$", full_line):
                    src = src.replace(full_line, re.sub(r"\.\s*$", ".tmp", full_line), 1)
                info = infer_expression(src, ln, m.start(1) + 1,
                                        index=self.app.index, path=self.path)
                member_names = info.get("members") or []
            except Exception:
                member_names = []
        if not member_names and not manual and n < 1:
            self._hide_completion()
            return
        if "#" in line or '"' in line:
            self._hide_completion()
            return
        all_names = member_names or self._symbols()
        low = word.lower()

        def fuzzy(name):
            n = name.lower()
            if not low:
                return 0
            if n.startswith(low):
                return 0
            i = 0
            for ch in n:
                if i < len(low) and ch == low[i]:
                    i += 1
            return 1 + (len(n) - i) / max(1, len(n)) if i == len(low) else None

        scored = []
        for name in all_names:
            s = fuzzy(name)
            if s is not None:
                scored.append((s, len(name), name))
        names = [x[2] for x in sorted(scored)][:12]
        if not names:
            self._hide_completion()
            return
        items = []
        for name in names:
            doc = BUILTIN_DOCS.get(name, "")
            sig = doc.split("：", 1)[0] if doc else ""
            items.append(name + ("  ·  " + sig if sig else ""))
        self._popup(items, word, lambda picked: self._accept_completion(picked, n))

    def _accept_completion(self, picked, n):
        name = picked.split("  ·  ", 1)[0]
        self.text.delete(f"insert-{n}c", "insert")
        self.text.insert("insert", name)
        self._hide_completion()
        if name in BUILTIN_DOCS or name in BUILTIN_NAMES:
            self.text.insert("insert", "(")
        self.text.focus_set()

    def _accept_current(self):
        if not getattr(self, "_pop", None):
            return False
        try:
            lb = self._pop_box
            picked = lb.get(lb.curselection()[0]) if lb.curselection() else lb.get(0)
            self._accept_completion(picked, len(getattr(self, "_pop_prefix", "")))
        except Exception:
            self._hide_completion()
        return True

    def _show_param_hint(self):
        before = self.text.get("insert linestart", "insert")
        depth, start = 0, -1
        for i in range(len(before) - 1, -1, -1):
            ch = before[i]
            if ch == ")":
                depth += 1
            elif ch == "(":
                if depth:
                    depth -= 1
                else:
                    start = i
                    break
        if start < 0:
            return
        wm = re.search(r"([A-Za-z_][A-Za-z0-9_]*|[一-龥]+)\s*$", before[:start])
        word = wm.group(1) if wm else ""
        if not word:
            return
        doc = BUILTIN_DOCS.get(word, "")
        sig = ""
        if not doc:
            # 4.1：先只看当前文件（纯字符串匹配，微秒级）——键入 "fib(" 时
            # 索引若在后台重建，旧写法会在 definition() 里等锁，界面直接冻住。
            src = self.text.get("1.0", "end-1c")
            m = re.search(r"(?m)^\s*(?:func|def)\s+" + re.escape(word) +
                          r"\s*\(([^)]*)\)", src)
            if m:
                sig = word + "(" + m.group(1) + ")"
            if not sig:
                try:
                    idx = self.app.index
                    # probe：不等锁、不触发重建；索引忙时返回 [] 直接放弃提示
                    syms = idx.probe(word, prefer_path=self.path) if hasattr(idx, "probe") else []
                except Exception:
                    syms = []
                for sym in syms:
                    text = (getattr(sym, "text", "") or "").strip()
                    m = re.search(r"(?:func|def)\s+" + re.escape(word) + r"\s*\(([^)]*)\)", text)
                    if m:
                        sig = word + "(" + m.group(1) + ")"
                        break
        if not sig and doc:
            m = re.search(r"\(([^)]*)\)", doc)
            sig = word + "(" + (m.group(1) if m else "") + ")"
        if not sig:
            return
        params = [p.strip() for p in sig[sig.find("(") + 1:sig.rfind(")")].split(",") if p.strip()]
        cur = before[start + 1:].count(",") if start >= 0 else 0
        lines = [sig, ""]
        for i, p in enumerate(params):
            lines.append(("▶ " if i == cur else "   ") + p)
        if not params:
            lines.append("   （无参数）")
        body = "\n".join(lines)
        self._hide_completion()
        self._kill_hint(getattr(self, "_hint", None))
        top = tk.Toplevel(self.text)
        top.overrideredirect(True)
        top.configure(bg=THEME["panel_alt"])
        tk.Label(top, text=body, bg=THEME["panel_alt"], fg=THEME["fg"],
                 font=(self.app.mono, max(9, self.app.font_size - 1), ), padx=9, pady=6,
                 justify="left").pack()
        bbox = self.text.bbox("insert") or (0, 0, 0, 20)
        top.geometry("+%d+%d" % (self.text.winfo_rootx() + bbox[0],
                                 self.text.winfo_rooty() + bbox[1] + bbox[3] + 4))
        self._hint = top
        self.after(5000, lambda: self._kill_hint(top))

    def _kill_hint(self, win):
        if getattr(self, "_hint", None) is win:
            self._hint = None
        try:
            win.destroy()
        except Exception:
            pass

    def _gutter_click(self, e):
        try:
            ln = int(self.text.index("@0,%d" % e.y).split(".")[0])
        except Exception:
            return
        if 18 <= getattr(e, "x", 99) <= 36 and ln in getattr(self, "_fold_ranges", {}):
            self._toggle_fold(ln)
            return
        if ln in self.breakpoints:
            self.breakpoints.discard(ln)
        else:
            self.breakpoints.add(ln)
        self.redraw_lineno()
        self.app.toast(("已设断点：第 %d 行" % ln) if ln in self.breakpoints else ("已取消断点：第 %d 行" % ln))

    def _gutter_cond(self, e):
        from tkinter import simpledialog
        try:
            ln = int(self.text.index("@0,%d" % e.y).split(".")[0])
        except Exception:
            return
        cond = simpledialog.askstring("条件断点", f"第 {ln} 行命中条件（留空表示无条件）：",
                                      initialvalue=self.bp_conditions.get(ln, ""), parent=self)
        if cond is None:
            return
        self.breakpoints.add(ln)
        if cond.strip():
            self.bp_conditions[ln] = cond.strip()
        else:
            self.bp_conditions.pop(ln, None)
        self.redraw_lineno()
        self.app.toast(f"断点 {ln}：" + (cond.strip() or "无条件"))

    def _goto_definition(self, e):
        try:
            idx = self.text.index("@%d,%d" % (e.x, e.y))
            line = int(idx.split(".")[0])
            col = int(idx.split(".")[1])
            text = self.text.get(f"{line}.0", f"{line}.end")
            m = re.search(r"[A-Za-z_][A-Za-z0-9_]*|[一-龥]+", text[max(0, col - 1):])
            if not m:
                return "break"
            word = m.group(0)
            src = self.text.get("1.0", "end-1c").split("\n")
            pat = re.compile(r"^\s*(?:func|def|class|var|const|let)\s+" + re.escape(word) + r"\b")
            for i, ln in enumerate(src, 1):
                if pat.search(ln):
                    self.text.mark_set("insert", f"{i}.0")
                    self.text.see(f"{i}.0")
                    self.text.tag_add("search", f"{i}.0", f"{i}.end")
                    self.after(600, lambda: self.text.tag_remove("search", "1.0", "end"))
                    return "break"
            # 跨文件：走项目级符号索引，不再线性扫全项目
            cur = os.path.abspath(self.path) if self.path else ""
            defs = [s for s in self.app.index.definition(word, self.path) if os.path.abspath(s.path) != cur]
            if defs:
                target = defs[0]
                self.app.open_path_at(target.path, target.line)
                return "break"
            self.app.toast("未找到定义：" + word)
        except Exception:
            pass
        return "break"

    def _hover_motion(self, e):
        try:
            self.after_cancel(getattr(self, "_hover_job", None))
        except Exception:
            pass
        self._hover_xy = (e.x, e.y)
        self._hover_job = self.after(650, self._show_hover)

    def _hide_hover(self):
        try:
            self.after_cancel(getattr(self, "_hover_job", None))
        except Exception:
            pass
        win = getattr(self, "_hover_win", None)
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
            self._hover_win = None

    def _show_hover(self):
        xy = getattr(self, "_hover_xy", None)
        if not xy:
            return
        try:
            idx = self.text.index("@%d,%d" % xy)
            line, col = idx.split(".")
            text = self.text.get(line + ".0", line + ".end")
            m = re.search(r"[A-Za-z_][A-Za-z0-9_]*|[一-龥]+", text[max(0, int(col) - 1):])
            if not m:
                return
            word = m.group(0)
            doc = BUILTIN_DOCS.get(word, "")
            if not doc:
                src = self.text.get("1.0", "end-1c")
                mm = re.search(r"(?m)^\s*(?:func|def|class|var|const|let)\s+" + re.escape(word) + r"\b.*", src)
                doc = mm.group(0).strip() if mm else ""
            if not doc:
                return
            self._hide_hover()
            top = tk.Toplevel(self.text)
            top.overrideredirect(True)
            top.configure(bg=THEME["border"])
            tk.Label(top, text=doc[:220], bg=THEME["panel_alt"], fg=THEME["fg"],
                     font=(self.app.mono, max(9, self.app.font_size - 1)), padx=9, pady=6,
                     justify="left", wraplength=520).pack(padx=1, pady=1)
            top.geometry("+%d+%d" % (self.text.winfo_rootx() + xy[0] + 16,
                                     self.text.winfo_rooty() + xy[1] + 22))
            self._hover_win = top
        except Exception:
            pass

    # ---------- 行号 ----------
    def _inlay_type(self, ln, line=None):
        """行尾 inlay：调试暂停时优先显示当前行局部值，否则做字面量类型推断。

        line 可由调用方整屏一次取回后传入（旧实现逐行 text.get，一屏 30 趟往返）。
        """
        dbg = getattr(self, "_debug_inline", None)
        if dbg and ln in dbg:
            return dbg[ln]
        if line is None:
            try:
                line = self.text.get("%d.0" % ln, "%d.end" % ln)
            except Exception:
                return ""
        s = line.strip()
        m = re.match(r"(?:(?:var|let|const|set)\s+)?[A-Za-z_\u4e00-\u9fff][\w\u4e00-\u9fff]*\s*=\s*(.*)", s)
        if not m:
            return ""
        rhs = m.group(1).split("//", 1)[0].strip()
        if re.match(r"[-+]?[0-9]", rhs):
            return "num"
        if rhs.startswith(('"', "'")):
            return "str"
        if rhs in ("true", "false"):
            return "bool"
        if rhs.startswith("["):
            return "arr"
        if rhs.startswith("{"):
            return "dict"
        if rhs.startswith("func") or rhs.startswith("def"):
            return "func"
        if rhs.startswith("new ") or rhs.startswith("class"):
            return "obj"
        return ""

    def redraw_lineno(self):
        c = self.lineno
        t = self.text
        try:
            top = int(t.index("@0,0").split(".")[0])
            bottom = int(t.index("@0,%d" % max(t.winfo_height(), 10)).split(".")[0])
            total = int(t.index("end-1c").split(".")[0])
        except Exception:
            return
        bottom = min(bottom + 1, total)
        cw = max(c.winfo_width(), 92 if getattr(self.app, "inlay_hints", True) else 62)
        ch = max(c.winfo_height(), 10)
        try:
            cur = int(t.index("insert").split(".")[0])
        except Exception:
            cur = -1
        info0 = t.dlineinfo(f"{top}.0")
        y0 = info0[1] if info0 else -1
        info_b = t.dlineinfo(f"{bottom}.0")
        yb = info_b[1] if info_b else -1
        # 可视区一次取回：旧实现每行一次 text.get，一屏 30 行就是 30 趟 Tcl 往返
        try:
            rows = t.get(f"{top}.0", f"{bottom}.end").split("\n")
        except Exception:
            rows = []
        want_hint = bool(getattr(self.app, "inlay_hints", True)) and not getattr(self, "_large_file", False)
        if want_hint:
            hint_key = []
            for ln in range(top, bottom + 1):
                k = ln - top
                hint_key.append(self._inlay_type(ln, rows[k] if k < len(rows) else ""))
            hints = hint_key
        else:
            hints = [""] * (bottom - top + 1)
        diag = {}
        for m in getattr(self, "_problem_marks", []) or []:
            try:
                diag[m[0]] = "err" if (len(m) < 3 or m[2] == "error") else "warn"
            except Exception:
                pass
        cov = getattr(self.app, "_last_coverage", None)
        cov_exec = getattr(self.app, "_coverage_exec", set())
        cov_offset = int(getattr(self.app, "_coverage_offset", 0) or 0)
        cov_target = getattr(self.app, "_coverage_target", None)
        cov_ok = bool(cov and cov_target and self.path and
                      os.path.abspath(cov_target) == os.path.abspath(self.path))
        # 装饰签名：不含滚动位置和光标行。只要装饰没变，纯滚动就不必重建整屏。
        deco = (cw, ch, want_hint, cov_ok, cov_offset, tuple(sorted(diag.items())),
                tuple(sorted(self.breakpoints)), tuple(sorted(self._folded)),
                tuple(sorted(getattr(self, "test_fails", ()) or ())), self._exec_line,
                id(cov) if cov_ok else 0, total)
        if (deco == self._ln_deco and self._ln_span and self._ln_map and y0 >= 0
                and not getattr(self.app, "word_wrap", False)):
            span_top, span_bottom, span_y0 = self._ln_span
            if span_bottom >= top and span_top <= bottom:
                # —— 纯滚动快路径：整体平移 + 只补新露出/删掉滚出的行 ——
                dy = y0 - span_y0
                if dy:
                    c.move("all", 0, dy)
                for ln in [x for x in self._ln_map if x < top or x > bottom]:
                    for item in self._ln_map.pop(ln):
                        c.delete(item)
                new_lines = [ln for ln in range(top, bottom + 1) if ln not in self._ln_map]
                self._ln_draw(new_lines, diag, cov_exec, cov_ok, cov, cov_offset,
                              hints, top, want_hint)
                self._ln_span = (top, bottom, y0)
                self._ln_cursor(cur, cw, ch)
                return
        # —— 全量重建 ——
        self._ln_map = {}
        self._ln_span = (top, bottom, y0)
        self._ln_deco = deco
        c.delete("all")
        c.create_line(cw - 1, 0, cw - 1, ch, fill=THEME["border_soft"])
        self._ln_draw(list(range(max(1, top), bottom + 1)), diag, cov_exec, cov_ok, cov,
                      cov_offset, hints, top, want_hint)
        self._ln_cursor(cur, cw, ch)

    def _ln_cursor(self, cur, cw, ch):
        """光标行高亮单独一组图元：换行/移光标只动这一组，不重建整屏。"""
        c = self.lineno
        for item in getattr(self, "_ln_cur_items", []):
            try:
                c.delete(item)
            except Exception:
                pass
        self._ln_cur_items = []
        if cur < 1:
            return
        info = self.text.dlineinfo(f"{cur}.0")
        if not info:
            return
        y, hh = info[1], info[3]
        self._ln_cur_items = [
            c.create_rectangle(0, y, cw - 1, y + hh, fill=THEME["hover_soft"], width=0),
            c.create_rectangle(0, y, 2, y + hh, fill=THEME["curline_mark"], width=0),
            c.create_text(cw - 12, y + hh // 2, text=str(cur), anchor="e",
                          fill=THEME["accent"], font=(self.app.mono, self.app.font_size - 1, "bold")),
        ]

    def _ln_draw(self, lines, diag, cov_exec, cov_ok, cov, cov_offset, hints, top, want_hint):
        """按行画行号与左侧装饰，并把生成的图元登记到 _ln_map[行号]，供快路径平移复用。"""
        c = self.lineno
        t = self.text
        mono = self.app.mono
        fsize = self.app.font_size
        cw = max(c.winfo_width(), 92 if getattr(self.app, "inlay_hints", True) else 62)
        for ln in lines:
            info = t.dlineinfo(f"{ln}.0")
            if not info:
                continue
            y, hh = info[1], info[3]
            items = []
            if ln == self._exec_line:
                items.append(c.create_text(21, y + hh / 2, text="▶", anchor="w", fill=THEME["green"],
                                           font=(mono, fsize - 2, "bold")))
            if ln in self.breakpoints:
                cond = ln in getattr(self, "bp_conditions", {})
                items.append(c.create_oval(7, y + hh / 2 - 4, 15, y + hh / 2 + 4,
                                           fill=THEME["red"], outline=THEME["yellow"] if cond else "",
                                           width=1 if cond else 0))
            if ln in getattr(self, "test_fails", ()):
                items.append(c.create_text(6, y + hh / 2, text="✖", anchor="w", fill=THEME["red"],
                                           font=(mono, max(7, fsize - 2), "bold")))
            if ln in self._fold_ranges:
                items.append(c.create_text(25, y + hh / 2,
                                           text="▾" if ln in self._folded else "▸",
                                           anchor="w", fill=THEME["accent"],
                                           font=(mono, fsize - 2, "bold")))
            if cov_ok and (ln - cov_offset) in cov_exec:
                hit = (cov or {}).get(ln - cov_offset, 0)
                items.append(c.create_rectangle(3, y + 1, 5, y + max(2, hh - 1),
                                                fill=THEME["green"] if hit else THEME["red"], width=0))
            if ln in diag:
                items.append(c.create_rectangle(6, y + max(1, hh - 2), cw - 14, y + max(1, hh - 1),
                                                fill=THEME["red"] if diag[ln] == "err" else THEME["yellow"],
                                                width=0))
            if want_hint:
                hint = hints[ln - top] if 0 <= ln - top < len(hints) else ""
                if hint:
                    items.append(c.create_text(cw - 38, y + hh // 2, text=hint, anchor="e",
                                               fill=THEME["doc"], font=(mono, max(7, fsize - 3))))
            items.append(c.create_text(cw - 12, y + hh // 2, text=str(ln), anchor="e",
                                       fill=THEME["muted_dim"], font=(mono, fsize - 1)))
            self._ln_map[ln] = items

    # ---------- 高亮 ----------
    def highlight(self, start_line=None, end_line=None):
        """重绘语法高亮（逐行增量化）。

        start_line / end_line 是 1 起行号；虚拟窗口传窗口内相对行号。

        三条等价加速：
          1) 大文件只读取可视窗口那几十行，不再整篇 get + split；
          2) 每行切词结果按「行号 → (文本, 语义版本, 起始状态, 结束状态, 区间)」缓存，
             只有内容或跨行状态真的变了的行才重新切词、重新打标；
          3) 同一 tag 的所有区间攒起来，一趟 tag_add 批量下发。
        着色结果与旧实现逐字符一致。
        """
        self._hl_job = None
        t = self.text
        try:
            total_lines = max(1, int(t.index("end-1c").split(".")[0]))
        except Exception:
            return
        forced = start_line is not None or end_line is not None
        if forced:
            try:
                start_line = max(1, min(int(start_line or 1), total_lines))
                end_line = max(start_line, min(int(end_line or total_lines), total_lines))
            except Exception:
                start_line, end_line = 1, total_lines
            self._hl_range = (start_line, end_line)
        else:
            large = total_lines > 400 or getattr(self, "_large_file", False)
            # 大文件只重绘可视窗口，避免整篇 tag 反复增删导致卡顿
            if large:
                try:
                    start_line = max(1, int(t.index("@0,0").split(".")[0]) - 60)
                    end_line = min(total_lines, int(
                        t.index("@0,%d" % max(1, t.winfo_height())).split(".")[0]) + 60)
                except Exception:
                    start_line, end_line = 1, total_lines
                self._hl_range = (start_line, end_line)
            else:
                start_line, end_line = 1, total_lines
                self._hl_range = None
        tag_start, tag_end = f"{start_line}.0", f"{end_line}.end"

        # 语义着色需要全文；只有小文件（≤1200 行）和虚拟窗口才整篇读
        read_full = forced or total_lines <= 1200
        if read_full:
            content = t.get("1.0", "end-1c")
            lines = content.split("\n")
            win_lines, win_off = lines, 1
        else:
            content = None
            lines = None
            win_lines = t.get(f"{start_line}.0", f"{end_line}.end").split("\n")
            win_off = start_line
        sem_src = content if (content is not None and not forced) else "\n".join(win_lines)

        semantic_on = bool(getattr(self.app, "semantic_highlight", True))
        virt_cache = getattr(self, "_virtual_sem_cache", None)
        if virt_cache is not None:
            m = virt_cache.get(getattr(self, "_virtual_start", -1), {})
            if m is not self._sem_map:
                self._sem_map = m
                self._sem_ver += 1
        elif (content is not None and semantic_on and not getattr(self, "_sem_dirty", False)
                and len(content) <= 200_000 and total_lines <= 1200):
            sem_key = (len(content), hash(content))
            if sem_key != getattr(self, "_sem_map_key", None):
                self._sem_map = semantic_symbol_map(sem_src)
                self._sem_map_cache = self._sem_map
                self._sem_map_key = sem_key
                self._sem_ver += 1

        if (not forced and not getattr(self, "_virtual_no_index", False) and semantic_on
                and getattr(self, "path", "") and content is not None
                and len(content) <= 200_000 and total_lines <= 1200
                and not getattr(self, "_sem_dirty", False)):
            key = (self.path, len(content), hash(content))
            if key != getattr(self, "_sem_cache_key", None):
                try:
                    self._sem_pos = self.app.index.semantic_positions(self.path, content)
                    self._sem_pos_cache = self._sem_pos
                    self._sem_cache_key = key
                    self._sem_ver += 1
                except Exception:
                    pass
        elif not getattr(self, "_sem_dirty", False) and (self._sem_pos or self._sem_map):
            # 超阈值文件不做整份语义分析，保留词法高亮即可。
            self._sem_pos = {}
            self._sem_map = {}
            self._sem_ver += 1

        sem_pos = self._sem_pos
        sem_map = self._sem_map
        nbr = len(BRACKET_COLORS)

        # —— 逐行比对：只有变了的行进 dirty，其余行连标签都不碰 ——
        ver = (self._sem_ver, getattr(self, "_virtual_start", -1))
        cache = self._lex_cache
        spans = {}
        dirty = []
        state = (0, False, None)
        for ln in range(start_line, end_line + 1):
            k = ln - win_off
            if k < 0 or k >= len(win_lines):
                break
            line = win_lines[k]
            ent = cache.get(ln)
            if (ent is not None and ent[0] == line and ent[1] == ver
                    and ent[2] == state):
                state = ent[3]
                continue
            dirty.append(ln)
            state_in = state
            line_spans = {}
            state = _lex_line(line, ln, state, sem_pos, sem_map, semantic_on, line_spans, nbr)
            if len(cache) > 5000:
                cache.clear()
            cache[ln] = (line, ver, state_in, state, line_spans)
        self._bdepth = state[0]

        if dirty and len(dirty) <= 24 and (end_line - start_line + 1) > 40:
            # 常态：只动脏行。先按行撤掉这 21 个 tag，再批量补回
            for ln in dirty:
                for tag in _HL_TAGS:
                    t.tag_remove(tag, f"{ln}.0", f"{ln}.end")
                for tag, pairs in cache[ln][4].items():
                    lst = spans.get(tag)
                    if lst is None:
                        spans[tag] = list(pairs)
                    else:
                        lst.extend(pairs)
        elif dirty:
            # 整窗重铺：如回车导致行号整体位移
            for tag in _HL_TAGS:
                t.tag_remove(tag, tag_start, tag_end)
            for ln in range(start_line, end_line + 1):
                ent = cache.get(ln)
                if ent is None or ent[1] != ver:
                    continue
                for tag, pairs in ent[4].items():
                    lst = spans.get(tag)
                    if lst is None:
                        spans[tag] = list(pairs)
                    else:
                        lst.extend(pairs)

        for tag, pairs in spans.items():
            # 一趟 Tcl 调用带数百个索引对，比逐 token 往返少 5 倍开销
            step = 400
            for off in range(0, len(pairs), step):
                t.tag_add(tag, *pairs[off:off + step])

        # 折叠结构：小文件就地重算（O(n) 单趟），大文件推到停手后的空闲帧
        if self._folds_dirty:
            if lines is not None and total_lines <= 1500:
                old_folds = self._fold_ranges
                self._compute_folds(lines)
                self._folds_dirty = False
                if self._folds_job:
                    try:
                        self.after_cancel(self._folds_job)
                    except Exception:
                        pass
                    self._folds_job = None
                if old_folds != self._fold_ranges:
                    self.redraw_lineno()
            else:
                self._schedule_folds()
        self._reapply_folds()
        self._update_current_line()
        self._match_bracket()
        if getattr(self, "_mm_job", None) is None:
            self._mm_job = self.after(350, self._refresh_minimap)

    def _schedule_folds(self, delay=450):
        """编辑期间只登记脏标记，停手后再整篇重算折叠。"""
        if self._folds_job:
            try:
                self.after_cancel(self._folds_job)
            except Exception:
                pass
        self._folds_job = self.after(delay, self._recompute_folds)

    def _recompute_folds(self):
        self._folds_job = None
        self._folds_dirty = False
        try:
            lines = self.text.get("1.0", "end-1c").split("\n")
            old_folds = self._fold_ranges
            self._compute_folds(lines)
            self._reapply_folds()
            if old_folds != self._fold_ranges:
                self.redraw_lineno()
        except Exception:
            pass

    def _refresh_semantic(self):
        """输入停止后重算一次语义着色；输入期间不阻塞 UI。"""
        self._sem_job = None
        self._sem_dirty = False
        try:
            self.highlight()
        except Exception:
            pass

    def _refresh_minimap(self):
        self._mm_job = None
        try:
            total = int(self.text.index("end-1c").split(".")[0])
            if total > 6000:
                return
            self.minimap.redraw_map()
        except Exception:
            pass

    def _update_current_line(self):
        t = self.text
        try:
            line = int(t.index("insert").split(".")[0])
        except Exception:
            return
        if line == getattr(self, "_curline_no", None) and getattr(self, "_curline_tag", None):
            return
        prev = getattr(self, "_curline_tag", None)
        if prev:
            try:
                t.tag_remove("curline", prev[0], prev[1])
            except Exception:
                pass
        try:
            start = t.index("insert linestart")
            end = f"{start} +1line"
            t.tag_add("curline", start, end)
            t.tag_lower("curline")
            self._curline_tag = (start, end)
            self._curline_no = line
        except Exception:
            pass
        if self._breadcrumb_job:
            try:
                self.after_cancel(self._breadcrumb_job)
            except Exception:
                pass
        self._breadcrumb_job = self.after(120, self._flush_breadcrumb)

    def _flush_breadcrumb(self):
        self._breadcrumb_job = None
        try:
            self._update_breadcrumb()
        except Exception:
            pass

    @staticmethod
    def _indent_of(line):
        return len(line) - len(line.lstrip(" \t"))

    def _compute_folds(self, lines):
        """单趟栈式折叠计算（O(n)）。

        旧实现对每个块起点向后扫到缩进回落为止，嵌套深/文件大时退化成 O(n²)，
        8k 行文件单次扫描 20ms 以上。改成「遇缩进回落即出栈」的单次线性扫描，
        结果与旧算法逐行一致：folds[起始行(1起)] = 块末行(1起)。
        """
        folds = {}
        n = len(lines)
        starters = ("class ", "def ", "struct ", "if ", "elif ", "else", "for ",
                    "while ", "match ", "try", "catch")
        stack = []  # 每项：[缩进, 起始行下标(0起), 是否已有更深的子行]
        for i in range(n):
            line = lines[i]
            stripped = line.lstrip(" \t")
            if not stripped:
                continue
            indent = len(line) - len(stripped)
            # 注释行也参与「缩进回落即出栈」——旧算法把注释行当成会结束块的行
            while stack and indent <= stack[-1][0]:
                _, start, has_child = stack.pop()
                if has_child:
                    folds[start + 1] = i
            if stack:
                stack[-1][2] = True   # 上一层的块确认有子行
            if stripped[0] == "#" or stripped.startswith("//"):
                continue
            if stripped.startswith(starters):
                stack.append([indent, i, False])
        for _, start, has_child in stack:
            if has_child:
                folds[start + 1] = n
        self._fold_ranges = folds

    def _reapply_folds(self):
        t = self.text
        self._folded = {s for s in self._folded if s in self._fold_ranges}
        if not self._folded:
            if not self._fold_tags_live:
                return
            for tag in t.tag_names():
                if tag.startswith("fold_"):
                    t.tag_delete(tag)
            self._fold_tags_live = False
            return
        for tag in t.tag_names():
            if tag.startswith("fold_"):
                t.tag_delete(tag)
        for start in sorted(self._folded):
            end = self._fold_ranges[start]
            tag = "fold_%d" % start
            t.tag_config(tag, elide=True)
            t.tag_add(tag, f"{start + 1}.0", f"{end}.end")
        self._fold_tags_live = True

    def _toggle_fold(self, line=None):
        if line is None:
            try:
                line = int(self.text.index("insert").split(".")[0])
            except Exception:
                return
        if getattr(self, "_folds_dirty", False):
            # 折叠结构是 450ms 空闲后才重算的；用户此刻点箭头，先就地收敛，避免按到过期结构
            self._recompute_folds()
        if line not in self._fold_ranges:
            self.app.toast("当前行没有可折叠块")
            return
        if line in self._folded:
            self._folded.discard(line)
            self.app.toast("已展开第 %d 行" % line)
        else:
            self._folded.add(line)
            self.app.toast("已折叠第 %d 行（%d 行）" % (line, self._fold_ranges[line] - line))
        self._reapply_folds()
        self.redraw_lineno()

    def _update_breadcrumb(self):
        try:
            line = int(self.text.index("insert").split(".")[0])
            # 只往上读 300 行：面包屑最多取 3 层作用域，没必要整篇 get + split
            first = max(1, line - 300)
            rows = self.text.get(f"{first}.0", f"{line}.0").split("\n")
            stack = []
            for i in range(line - 1, first - 1, -1):
                row = rows[i - first]
                s = row.strip()
                if s.startswith(("class ", "def ", "struct ")):
                    name = s.split("(", 1)[0].split(":", 1)[0].strip()
                    for prefix in ("class ", "def ", "struct "):
                        if name.startswith(prefix):
                            name = name[len(prefix):].strip()
                            break
                    if name and all(name != n for n, _ in stack):
                        stack.append((name, i + 1))
                        if len(stack) >= 3:
                            break
            base = os.path.basename(self.path) if self.path else "未命名"
            visible = list(reversed(stack))
            text = base + ("  ›  " + "  ›  ".join(n for n, _ in visible) if visible else "")
            if len(text) > 100:
                text = text[:97] + "…"
            self._bc_items = [(base, 1)] + visible
            if text != self._bc_text:
                self._bc_text = text
                self.breadcrumb.configure(text=text)
            try:
                scope = "  ›  ".join(n for n, _ in visible)
                self.sticky_scope.configure(text=("作用域  " + scope) if scope else "")
            except Exception:
                pass
        except Exception:
            pass

    def _breadcrumb_click(self, e=None):
        if not self._bc_items:
            return
        try:
            import tkinter.font as tkfont
            font = tkfont.Font(family="Microsoft YaHei UI", size=8)
            x = max(0, e.x - 2)
            pos = 0
            hit = self._bc_items[-1]
            for item, line in self._bc_items:
                w = font.measure(item)
                if x <= pos + w + 2:
                    hit = (item, line)
                    break
                pos += w + font.measure("  ›  ")
            self.text.mark_set("insert", f"{hit[1]}.0")
            self.text.see("insert")
            self.focus_text()
        except Exception:
            pass

    def select_next_occurrence(self, e=None):
        t = self.text
        selected = None
        try:
            word = t.get("sel.first", "sel.last")
            selected = t.index("sel.last")
        except tk.TclError:
            word, _ = self._word_before()
        word = (word or "").strip()
        if not word or "\n" in word:
            return "break"
        start = self._last_occ or selected or t.index("insert")
        try:
            idx = t.search(re.escape(word), start, stopindex="end", regexp=True)
            if not idx:
                idx = t.search(re.escape(word), "1.0", stopindex="end", regexp=True)
            if idx:
                end = f"{idx}+{len(word)}c"
                t.tag_add("sel", idx, end)
                t.mark_set("insert", end)
                t.see(idx)
                self._last_occ = end
        except Exception:
            pass
        return "break"

    def _rect_start(self, e=None):
        self._rect_anchor = (self.text.index(f"@{e.x},{e.y}"))
        self.text.tag_remove("sel", "1.0", "end")
        return "break"

    def _rect_update(self, e=None):
        if not self._rect_anchor:
            return "break"
        a = self._rect_anchor.split(".")
        b = self.text.index(f"@{e.x},{e.y}").split(".")
        l1, l2 = sorted((int(a[0]), int(b[0])))
        c1, c2 = sorted((int(a[1]), int(b[1])))
        self.text.tag_remove("sel", "1.0", "end")
        for ln in range(l1, l2 + 1):
            end = self.text.index(f"{ln}.end").split(".")
            hi = min(c2, int(end[1]))
            if hi > c1:
                self.text.tag_add("sel", f"{ln}.{c1}", f"{ln}.{hi}")
        return "break"

    def _match_bracket(self):
        t = self.text
        try:
            near = t.get("insert-1c", "insert+1c")
        except Exception:
            return
        if not any(c in "()[]{}" for c in near):
            t.tag_remove("bracket", "1.0", "end")
            return
        t.tag_remove("bracket", "1.0", "end")
        try:
            full = t.get("1.0", "end")
            off = len(t.get("1.0", "insert"))
        except Exception:
            return
        if off >= len(full):
            off = len(full) - 1
        pairs = {"(": ")", "[": "]", "{": "}"}
        rev = {")": "(", "]": "[", "}": "{"}
        ch, pos = None, off
        if 0 <= off < len(full) and full[off] in "([{)]}":
            ch = full[off]
        elif off - 1 >= 0 and full[off - 1] in "([{)]}":
            ch, pos = full[off - 1], off - 1
        if not ch:
            return
        if ch in pairs:
            depth = 0
            for k in range(pos, len(full)):
                if full[k] == ch:
                    depth += 1
                elif full[k] == pairs[ch]:
                    depth -= 1
                    if depth == 0:
                        t.tag_add("bracket", f"1.0 +{pos}c", f"1.0 +{k + 1}c")
                        return
        elif ch in rev:
            depth = 0
            for k in range(pos, -1, -1):
                if full[k] == ch:
                    depth += 1
                elif full[k] == rev[ch]:
                    depth -= 1
                    if depth == 0:
                        t.tag_add("bracket", f"1.0 +{k}c", f"1.0 +{pos + 1}c")
                        return

    # ---------- 编辑增强 ----------
    _PAIRS = {"(": ")", "[": "]", "{": "}", '"': '"', "'": "'"}

    def _edit_context(self):
        """返回当前行光标前的简单上下文：code / string / comment。"""
        prefix = self.text.get("insert linestart", "insert")
        quote = None
        i = 0
        while i < len(prefix):
            ch = prefix[i]
            if quote:
                if ch == "\\":
                    i += 2
                    continue
                if ch == quote:
                    quote = None
            else:
                if ch in ("'", '"'):
                    quote = ch
                elif ch == "#":
                    return "comment"
            i += 1
        return "string" if quote else "code"

    def _auto_pair(self, e=None):
        """自动配对括号/引号：选中则包裹，空位置成对插入，右符号跳过。"""
        if e is None or not getattr(e, "char", ""):
            return None
        if not bool(getattr(self.app, "auto_pair", True)):
            return None
        if getattr(e, "state", 0) & 0x4:  # Ctrl 组合键不拦截
            return None
        if getattr(self, "_mc_marks", None):
            return None
        ch = getattr(e, "char", "")
        if ch not in self._PAIRS:
            return None
        t = self.text
        ctx = self._edit_context()
        nxt = t.get("insert", "insert+1c")
        if ctx != "code":
            if ctx == "string" and ch in ("'", '"') and nxt == ch:
                t.mark_set("insert", "insert+1c")
                return "break"
            return None
        try:
            a, b = t.index("sel.first"), t.index("sel.last")
        except tk.TclError:
            a = b = None
        if a and b and a != b:
            selected = t.get(a, b)
            t.delete(a, b)
            t.insert(a, ch + selected + self._PAIRS[ch])
            inner_a = t.index(f"{a}+1c")
            inner_b = t.index(f"{inner_a}+{len(selected)}c")
            t.tag_add("sel", inner_a, inner_b)
            t.mark_set("insert", inner_b)
            return "break"
        if nxt == ch and ch in (")", "]", "}", '"', "'"):
            t.mark_set("insert", "insert+1c")
            return "break"
        if ch == "'":
            prev = t.get("insert-1c", "insert")
            if prev and (prev.isalnum() or prev == "_"):
                return None
        t.insert("insert", ch + self._PAIRS[ch])
        t.mark_set("insert", "insert-1c")
        return "break"

    def _smart_backspace(self, e=None):
        """空配对上一次退格删掉两边；多光标模式下让原逻辑先处理。"""
        if not bool(getattr(self.app, "auto_pair", True)):
            return None
        if getattr(self, "_mc_marks", None):
            return None
        t = self.text
        try:
            t.index("sel.first")
            return None
        except tk.TclError:
            pass
        if t.compare("insert", "==", "insert linestart"):
            return None
        prev = t.get("insert-1c", "insert")
        nxt = t.get("insert", "insert+1c")
        if prev in "([{" and self._PAIRS.get(prev) == nxt:
            t.delete("insert-1c", "insert+1c")
            return "break"
        if prev and prev == nxt and prev in ("'", '"'):
            t.delete("insert-1c", "insert+1c")
            return "break"
        return None

    def _smart_home(self, e=None):
        """Home 在行首和第一个非空格之间切换。"""
        t = self.text
        line = t.index("insert linestart")
        content = t.get(line, f"{line} lineend")
        first = len(content) - len(content.lstrip(" \t"))
        col = int(t.index("insert").split(".")[1])
        target = 0 if col == first else first
        t.mark_set("insert", f"{line.split('.')[0]}.{target}")
        t.see("insert")
        return "break"

    def _delete_word_before(self, e=None):
        """Ctrl+Backspace：删掉光标前一个词，中文按连续字处理。"""
        t = self.text
        try:
            t.delete("sel.first", "sel.last")
            return "break"
        except tk.TclError:
            pass
        if t.compare("insert", "==", "insert linestart"):
            if t.compare("insert", "==", "1.0"):
                return "break"
            t.delete("insert-1c", "insert")
            return "break"
        prefix = t.get("insert linestart", "insert")
        m = re.search(r"(\s+|[\w\u4e00-\u9fff]+|[^\w\s]+)$", prefix)
        if not m:
            return None
        t.delete(f"insert-{len(m.group(0))}c", "insert")
        return "break"

    def _line_range(self):
        t = self.text
        try:
            a, b = t.index("sel.first"), t.index("sel.last")
        except tk.TclError:
            ln = int(t.index("insert").split(".")[0])
            return ln, ln, False
        start = int(a.split(".")[0])
        end = int(b.split(".")[0])
        if b.endswith(".0") and end > start:
            end -= 1
        return start, end, True

    def _delete_lines(self, e=None):
        """Ctrl+Shift+K：删除当前行或选中行，并保持相邻行完整。"""
        t = self.text
        start, end, _ = self._line_range()
        total = int(t.index("end-1c").split(".")[0])
        try:
            t.edit_separator()
            if end < total:
                t.delete(f"{start}.0", f"{end + 1}.0")
            elif start > 1:
                t.delete(f"{start - 1}.end", f"{end}.end")
            else:
                t.delete("1.0", "end")
            t.edit_separator()
        except tk.TclError:
            pass
        return "break"

    def _move_lines(self, delta, e=None):
        """Alt+↑/↓：上下移动当前行；有选区时整块移动。"""
        t = self.text
        start, end, had_sel = self._line_range()
        total = int(t.index("end-1c").split(".")[0])
        if delta < 0 and start <= 1:
            return "break"
        if delta > 0 and end >= total:
            return "break"
        col = int(t.index("insert").split(".")[1])
        if start == end:
            ln = start
            if delta < 0:
                prev = t.get(f"{ln - 1}.0", f"{ln - 1}.end")
                cur = t.get(f"{ln}.0", f"{ln}.end")
                t.delete(f"{ln - 1}.0", f"{ln}.end")
                t.insert(f"{ln - 1}.0", cur + "\n" + prev)
                t.mark_set("insert", f"{ln - 1}.{col}")
            else:
                nxt_line = t.get(f"{ln + 1}.0", f"{ln + 1}.end")
                cur = t.get(f"{ln}.0", f"{ln}.end")
                t.delete(f"{ln}.0", f"{ln + 1}.end")
                t.insert(f"{ln}.0", nxt_line + "\n" + cur)
                t.mark_set("insert", f"{ln + 1}.{col}")
            t.see("insert")
            return "break"
        lines = t.get("1.0", "end-1c").split("\n")
        block = lines[start - 1:end]
        rest = lines[:start - 1] + lines[end:]
        dest = (start - 2) if delta < 0 else start
        rest[dest:dest] = block
        new_text = "\n".join(rest)
        try:
            t.edit_separator()
            t.delete("1.0", "end")
            t.insert("1.0", new_text)
            t.edit_separator()
            new_start = dest + 1
            new_end = new_start + len(block) - 1
            if had_sel:
                t.tag_add("sel", f"{new_start}.0", f"{new_end}.end")
            else:
                t.mark_set("insert", f"{new_start}.{col}")
            t.see("insert")
        except tk.TclError:
            pass
        return "break"

    def _auto_indent(self, e=None):
        if self._accept_current():
            return "break"
        t = self.text
        line = t.get("insert linestart", "insert")
        indent = re.match(r"[ \t]*", line).group(0)
        stripped = line.strip()
        extra = ""
        if stripped.endswith(":") or re.match(
                r"(if|elif|else|elseif|while|for|def|func|class|struct|try|catch|except|finally|match|switch|case|default|repeat|loop|with|do)\b",
                stripped):
            extra = " " * getattr(self.app, "indent_width", 4)
        t.insert("insert", "\n" + indent + extra)
        t.see("insert")
        return "break"

    def _indent(self, e=None):
        if self._accept_current():
            return "break"
        t = self.text
        width = " " * getattr(self.app, "indent_width", 4)
        try:
            sel_start = t.index("sel.first")
            sel_end = t.index("sel.last")
        except tk.TclError:
            sel_start = sel_end = None
        if sel_start:
            start = int(sel_start.split(".")[0])
            end = int(sel_end.split(".")[0])
            if sel_end.endswith(".0") and end > start:
                end -= 1
            for ln in range(start, end + 1):
                t.insert(f"{ln}.0", width)
            t.tag_remove("sel", "1.0", "end")
            try:
                t.tag_add("sel", f"{start}.0", f"{end}.end")
            except tk.TclError:
                pass
            return "break"
        t.insert("insert", width)
        return "break"

    def _unindent(self, e=None):
        t = self.text
        width = getattr(self.app, "indent_width", 4)
        try:
            sel_start = t.index("sel.first")
            sel_end = t.index("sel.last")
        except tk.TclError:
            sel_start = sel_end = None
        if sel_start:
            start = int(sel_start.split(".")[0])
            end = int(sel_end.split(".")[0])
            if sel_end.endswith(".0") and end > start:
                end -= 1
            lines = list(range(start, end + 1))
        else:
            lines = [int(t.index("insert").split(".")[0])]
        for ln in lines:
            head = t.get(f"{ln}.0", f"{ln}.0+{width}c")
            if head.startswith(" " * width):
                t.delete(f"{ln}.0", f"{ln}.0+{width}c")
            elif head.startswith("\t"):
                t.delete(f"{ln}.0", f"{ln}.0+1c")
            else:
                m = re.match(r" +", head)
                if m:
                    t.delete(f"{ln}.0", f"{ln}.0+{len(m.group(0))}c")
        if sel_start:
            t.tag_remove("sel", "1.0", "end")
            try:
                t.tag_add("sel", f"{start}.0", f"{end}.end")
            except tk.TclError:
                pass
        return "break"

    # ---------- 查找 ----------
    def find_all(self, needle):
        self.text.tag_remove("search", "1.0", "end")
        if not needle:
            return 0
        count = 0
        idx = "1.0"
        while True:
            idx = self.text.search(needle, idx, stopindex="end", nocase=True)
            if not idx:
                break
            end = f"{idx}+{len(needle)}c"
            self.text.tag_add("search", idx, end)
            count += 1
            idx = end
        self.text.tag_raise("search")
        return count

    def find_next(self, needle):
        if not needle:
            return
        pos = self.text.search(needle, "insert", stopindex="end", nocase=True)
        if not pos:
            pos = self.text.search(needle, "1.0", stopindex="end", nocase=True)
        if pos:
            self.text.mark_set("insert", f"{pos}+{len(needle)}c")
            self.text.see(pos)
            self.text.focus_set()

    def focus_text(self):
        self.text.focus_set()

