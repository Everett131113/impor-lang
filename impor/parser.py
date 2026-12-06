# -*- coding: utf-8 -*-
"""
Impor (I++) 递归下降解析器。

语法要点（v4）：
  - 缩进或大括号定义代码块；if/while/for/def/try/catch/finally/class 后的冒号可省略
  - var / set 声明变量；nonlocal set / global set 声明作用域
  - 函数只写 `def`；`func` 已从关键词表和 parser 删除
  - 无限循环只写 `while true`；`loop` 已删除
  - 三元表达式：条件 ? 真值 : 假值
  - import math | import important.math | import math as m
  - try / catch err / catch Type err / catch Type, err / finally
  - super() 调用父类方法
"""

from .ast_nodes import (
    Num, Str, FStr, Bool, Null, Var, Pipe, ExprStmt, AttrGet, AttrSet, BinOp, UnaryOp, TernaryExpr,
    Assign, CompoundAssign, Print, If, While, For, Def, Return, Call,
    NewInstance, SuperCall, Break, Continue, ExitScript, ClsOut,
    ListLit, DictLit, IndexGet, IndexSet, Slice, ImportNode, FromImportNode,
    ExportNode, AssertNode, Block, Defer, TryCatch,
    ClassDef, ExceptionDef, Raise, MatchNode, BindingPattern, AdtPattern, Lambda, Await,
    TypeTest, WithNode, YieldNode,
)
from .errors import ImporSyntaxError, hint_for
from .lexer import TOK_OP, TOK_NUM, TOK_STR, TOK_FSTR, TOK_ID, TOK_KEY, TOK_EOF, TOK_INDENT, TOK_DEDENT, TOK_NEWLINE, TOK_DOC, unescape_impor, UNIMPLEMENTED_KEYWORDS


def _normalize_type_text(text):
    """把类型标注规范成无空格文本；保留 `?`、`<...>` 与 `|` 结构。"""
    text = "".join(str(text or "").split())
    return text


class Parser:
    def __init__(self, tokens, filename=None):
        self.toks = tokens
        self.pos = 0
        self.filename = filename  # v2.10 源码位置：文件名
        # v3.8：enum 成员表。enum 是软关键字，解析期脱糖成
        # `__enum_类型_成员` 全局整型常量，避免三端各自维护静态字段。
        self._enum_members = {}   # 类型名 -> {成员名: 脱糖变量名}
        self._enum_order = {}     # 类型名 -> [成员名]（声明顺序，供穷尽性检查）
        # 3.2.1：带载荷 ADT。类型名 -> {成员名: [字段名]}；空表示无载荷变体。
        self._adt_types = {}
        # 最近一次 _parse_block 是否为大括号块。_peek_continuation 据此决定
        # 能不能跨 DEDENT 找 else / elif（缩进块不许跨层）。
        self._blk_brace = False

    def _peek_ln_col(self, offset=0):
        """v2.10：当前（或偏移）token 的 (行号, 列号)。"""
        t = self.peek(offset)
        return t.line, t.col

    # ---------- 基础 ----------
    def peek(self, offset=0):
        idx = self.pos + offset
        return self.toks[idx] if idx < len(self.toks) else self.toks[-1]

    def consume(self):
        t = self.peek()
        self.pos += 1
        return t

    def expect(self, typ, val=None):
        t = self.consume()
        if t.type != typ:
            raise ImporSyntaxError(f"期望{typ}，得到 {t.value!r}", t.line, t.col, self.filename, hint_for("expect"))
        if val is not None and t.value != val:
            raise ImporSyntaxError(f"期望 {val!r}，得到 {t.value!r}", t.line, t.col, self.filename, hint_for("expect"))
        return t

    def _is_key(self, word):
        t = self.peek()
        if t.type != TOK_KEY:
            return False
        return t.value in word if isinstance(word, tuple) else t.value == word

    def _is_op(self, val):
        t = self.peek()
        if t.type != TOK_OP:
            return False
        return t.value in val if isinstance(val, tuple) else t.value == val

    def _opt_colon(self):
        """块引导符只接受 `:`；`then` / `do` / `则` 已随兼容层删除。"""
        if self._is_op(":"):
            self.consume()

    def _skip_semis(self):
        while self._is_op(";"):
            self.consume()

    def _skip_fill(self):
        """跳过换行/缩进残留（用于括号内续行、catch/finally 前的换行）。"""
        while self.peek().type in (TOK_NEWLINE, TOK_INDENT):
            self.consume()

    def _skip_layout(self):
        """v4.3.1：字面量 / 调用参数跨行时的排版记号。

        与 _skip_fill 的区别是连 DEDENT 一起吞：`{` 在词法层不参与括号深度，
        所以换行写在 `{` 里面会同时留下 NEWLINE / INDENT / DEDENT 三种排版记号，
        只跳前两种会在 `}` 前卡住（历史缺陷：多行字典报「表达式缺失」E1099）。
        """
        while self.peek().type in (TOK_NEWLINE, TOK_INDENT, TOK_DEDENT):
            self.consume()

    def _peek_continuation(self, words):
        """块收尾后探测：换行之后紧跟的是不是 words 里的关键字。

        5.17.3：修「`}` 之后换行写 else / elif 报 E2002」。
        块解析完游标停在 NEWLINE（多行块还可能残留 INDENT / DEDENT）上，
        直接找 elif/else 永远找不到，于是块被提前收束、下一行的关键字成了孤儿。

        这里先临时跳过排版记号看下一个 token；命中就停在那里由调用方 consume，
        不命中就把游标原样恢复——**必须恢复**，否则会把「块结束的换行」一起吃掉，
        让 `if c { ... }` 后面紧跟的独立语句和 if 粘连（这是照抄 try 的
        _skip_fill 会踩的坑：try 后面 catch 必须存在，吃掉换行没副作用，if 不是）。
        """
        saved = self.pos
        if getattr(self, "_blk_brace", False):
            # 大括号块：`}` 内部的缩进会留下 INDENT / DEDENT 残留，必须一并跳过
            self._skip_layout()
        else:
            # 缩进块：**不许跳 DEDENT**。块收尾已经消耗掉自己那一层 DEDENT，
            # 所以同层的 else / elif 前面必然是 0 个 DEDENT；一旦出现 DEDENT，
            # 说明这个关键字属于更外层的 if，跨层抢夺会导致后续 else 连锁错位。
            # 5.17.3 之前的 `_skip_layout()` 在这里不看层级，是 E2002 的真因。
            while self.peek().type in (TOK_NEWLINE, TOK_INDENT):
                self.consume()
        if self._is_key(words):
            return True
        self.pos = saved
        return False

    def _parse_catch_head(self):
        """解析 `catch` 之后、块之前的部分：类型名与变量名都可省略。

        认这几种写法：`catch { }`、`catch e { }`、`catch T e { }`、`catch T, e { }`、
        `catch (T, e) { }`、`catch (e) { }`。返回 (err_type|None, err_var)。
        省略变量时用内部名 __err 接收异常，catch 体照常执行。

        5.17.3 从 try 分支里抽出来，供多 catch 循环复用。
        """
        et, ev = None, None
        self._skip_fill()
        # v3.4：catch 后的变量可省略，也可加括号：catch { } / catch (e) { }
        if self._is_op("("):
            self.consume()
            self._skip_fill()
            first = self.expect(TOK_ID).value
            self._skip_fill()
            if self._is_op(","):
                self.consume()
                self._skip_fill()
                et = first
                ev = self.expect(TOK_ID).value
            else:
                ev = first
            self._skip_fill()
            self.expect(TOK_OP, ")")
        else:
            nxt1 = self.peek()
            if nxt1.type == TOK_ID:
                nxt2 = self.peek(1)
                if nxt2.type == TOK_ID:
                    et = self.expect(TOK_ID).value
                    ev = self.expect(TOK_ID).value
                elif nxt2.type == TOK_OP and nxt2.value == ",":
                    et = self.expect(TOK_ID).value
                    self.expect(TOK_OP, ",")
                    ev = self.expect(TOK_ID).value
                else:
                    ev = self.expect(TOK_ID).value
        return et, (ev or "__err")  # 省略变量时用内部名接收异常

    def _skip_type_annotation(self):
        """v7.3：读取类型注解并返回规范化文本（不再丢弃）。

        支持 var x: int / def f(a: int, b: str) -> int / 泛型 List<int> /
        nullable int? 这类写法。遇到 `=`、`,`、`)`、`;`、`{`、`}` 或行尾即停止。
        """
        parts = []
        depth = 0
        while True:
            t = self.peek()
            if t.type in (TOK_NEWLINE, TOK_EOF):
                break
            if t.type == TOK_OP and t.value in ("(", "[", "<"):
                depth += 1
            elif t.type == TOK_OP and t.value in (")", "]", ">"):
                if depth == 0:
                    break
                depth -= 1
            elif depth == 0 and t.type == TOK_OP and t.value in ("=", ",", ";", "{", "}", ":"):
                break
            parts.append(str(t.value))
            self.consume()
        return _normalize_type_text("".join(parts))


    # ---------- 表达式 ----------
    def expr(self):
        return self.ternary()

    def ternary(self):
        n = self.pipe_expr()
        if self._is_op("?"):
            ln, cl = self._peek_ln_col()
            self.consume()
            te = self.expr()
            self.expect(TOK_OP, ":")
            fe = self.expr()
            return TernaryExpr(n, te, fe, ln, cl)
        return n

    def pipe_expr(self):
        # v2.9 管道运算符：x |> f(1) == f(x, 1)；左结合，优先级低于 ?:、高于 or
        n = self.or_expr()
        while self._is_op("|>"):
            ln, cl = self._peek_ln_col()
            self.consume()
            n = Pipe(n, self.or_expr(), ln, cl)
        return n

    def or_expr(self):
        n = self.and_expr()
        while self._is_key("or") or self._is_op("||"):
            ln, cl = self._peek_ln_col()
            self.consume()
            n = BinOp(n, "or", self.and_expr(), ln, cl)
        return n

    def and_expr(self):
        n = self.not_expr()
        while self._is_key("and") or self._is_op("&&"):
            ln, cl = self._peek_ln_col()
            self.consume()
            n = BinOp(n, "and", self.not_expr(), ln, cl)
        return n

    def _await_has_operand(self):
        """v3.7.2：await 软关键字判定——后面确实接了表达式才按 await 解析。"""
        nxt = self.peek(1)
        if nxt.type in (TOK_ID, TOK_NUM, TOK_STR, TOK_FSTR, TOK_KEY):
            return True
        if nxt.type == TOK_OP and nxt.value in ("(", "[", "{", "!", "-", "+"):
            return True
        return False

    def not_expr(self):
        # v3.11：await 尚未实现；只在不接操作数时保留为普通标识符，接表达式必须拒绝。
        if self.peek().value == "await" and self._await_has_operand():
            t = self.peek()
            self._unimplemented(t, "await")
        if self._is_key("not") or self._is_op("!"):
            ln, cl = self._peek_ln_col()
            self.consume()
            return UnaryOp("not", self.neg(), ln, cl)
        return self.neg()

    def neg(self):
        if self._is_op("-"):
            ln, cl = self._peek_ln_col()
            self.consume()
            return UnaryOp("-", self.neg(), ln, cl)
        if self._is_op("+"):
            ln, cl = self._peek_ln_col()
            self.consume()
            return UnaryOp("+", self.neg(), ln, cl)
        return self.cmp()

    def _rhs(self, lower):
        """二元/比较运算符右侧：支持一元正负号（语法宽松，如 a != -1、x * -2）。"""
        if self._is_op(("-", "+")):
            ln, cl = self._peek_ln_col()
            op = self.consume()
            return UnaryOp(op.value, self._rhs(lower), ln, cl)
        return lower()

    def cmp(self):
        n = self.add()
        while True:
            if self._is_op((">", "<", ">=", "<=", "==", "!=")):
                op = self.consume()
                n = BinOp(n, op.value, self._rhs(self.add), op.line, op.col)
                continue
            # 4.9.1 `x have int`：软关键字（不是保留字，避免撞已有标识符）。
            # 只在比较层这个位置生效，其他地方 `have` 仍是普通名字。
            t = self.peek()
            if t.type in (TOK_ID, TOK_KEY) and t.value == "have":
                ln, cl = t.line, t.col
                self.consume()
                ty = self.peek()
                if ty.type not in (TOK_ID, TOK_KEY):
                    raise ImporSyntaxError("have 后面要跟类型名，例如 x have int",
                                           ln, cl, self.filename, hint_for("expect"))
                self.consume()
                n = TypeTest(n, ty.value, ln, cl)
                continue
            return n

    def add(self):
        n = self.mul()
        while self._is_op(("+", "-")):
            op = self.consume()
            n = BinOp(n, op.value, self._rhs(self.mul), op.line, op.col)
        return n

    def mul(self):
        n = self.primary()
        while self._is_op(("*", "/", "%")):
            op = self.consume()
            n = BinOp(n, op.value, self._rhs(self.primary), op.line, op.col)
        return n

    def _parse_call_args(self):
        self.expect(TOK_OP, "(")
        args = []
        self._skip_layout()
        while not self._is_op(")"):
            args.append(self.expr())
            self._skip_layout()
            if self._is_op(","):
                self.consume()
                self._skip_layout()
        self.expect(TOK_OP, ")")
        return args

    def _parse_index_or_slice(self, node, ln, cl):
        """解析 [ ... ]：下标 a[i] 或切片 a[i:j] / a[:j] / a[i:j:k]。"""
        self.consume()  # [
        start = end = step = None
        if self._is_op(":"):
            self.consume()
        else:
            start = self.expr()
            if self._is_op(":"):
                self.consume()
            else:
                self.expect(TOK_OP, "]")
                return IndexGet(node, start, ln, cl)
        if not self._is_op("]") and not self._is_op(":"):
            end = self.expr()
        if self._is_op(":"):
            self.consume()
            if not self._is_op("]"):
                step = self.expr()
        self.expect(TOK_OP, "]")
        return Slice(node, start, end, step, ln, cl)

    def _postfix(self, node):
        """通用后缀链：任何表达式后面都能接 ()、[]、. ——
        之前只有标识符/字符串/this 走了后缀链，`[1,2,3][0]` 会被拆成两个实参，
        于是 print 直接打出 [1, 2, 3] [0]，退出码还是 0。这里统一收口。"""
        while self._is_op(("(", "[", ".")):
            ln, cl = self._peek_ln_col()
            if self._is_op("("):
                args = self._parse_call_args()
                node = Call(node, args, ln, cl)
            elif self._is_op("["):
                node = self._parse_index_or_slice(node, ln, cl)
            else:
                self.consume()
                attr = self.expect(TOK_ID).value
                node = AttrGet(node, attr, ln, cl)
        return node

    def primary(self):
        t = self.peek()

        # v5.3：lambda (a, b): a + b；也接受 lambda x: x * 2
        # v3.7.1：lambda 解封后可作普通标识符；只有后接参数或 '(' 时才按 lambda 表达式解析。
        if (t.type in (TOK_ID, TOK_KEY) and t.value == "lambda"
                and (self.peek(1).type == TOK_ID
                     or (self.peek(1).type == TOK_OP and self.peek(1).value == "("))):
            ln, cl = t.line, t.col
            self.consume()
            if self._is_op("("):
                params = self._parse_params()
            else:
                params = [self.expect(TOK_ID).value]
            self.expect(TOK_OP, ":")
            return Lambda(params, self.expr(), ln, cl)

        if t.type == TOK_KEY and t.value == "new":
            ln, cl = t.line, t.col
            self.consume()
            cn = self.expect(TOK_ID).value
            args = self._parse_call_args() if self._is_op("(") else []  # v3.4：new A 可省括号
            # 5.17.1：new A().方法() / new A().字段 是 OOP 最常用的一行长写法，
            # 原先解析器在 NewInstance 处直接返回，后面的 . 无处可接，只能报 E2002，
            # 逼用户先 var x = new A() 再 x.m()。这里接上通用后缀链。
            return self._postfix(NewInstance(cn, args, ln, cl))

        if t.type == TOK_KEY and t.value == "super":
            ln, cl = t.line, t.col
            self.consume()
            # v3.4：super() 的括号可省略（super.方法() 等价 super().方法()）
            if self._is_op("("):
                self.consume()
                self._skip_fill()
                self.expect(TOK_OP, ")")
            node = SuperCall(ln)
            while self._is_op(("(", "[", ".")):
                if self._is_op("("):
                    args = self._parse_call_args()
                    node = Call(node, args, ln, cl)
                elif self._is_op("["):
                    sln, cl = self._peek_ln_col()
                    node = self._parse_index_or_slice(node, sln)
                else:
                    sln, cl = self._peek_ln_col()
                    self.consume()
                    attr = self.expect(TOK_ID).value
                    node = AttrGet(node, attr, sln)
            return node

        if t.type == TOK_NUM:
            self.consume()
            return self._postfix(Num(t.value, t.line, t.col))
        if t.type == TOK_STR:
            self.consume()
            node = Str(t.value, t.line, t.col)
            # v3.3：字符串字面量后允许下标（"你好"[1] 取字符）
            return self._postfix(node)
        if t.type == TOK_FSTR:
            ln, cl = t.line, t.col
            self.consume()
            # v3.6.16：Tcl/Tk 的字体、颜色、布局常写 "{Segoe UI} 9"，
            # 花括号里是带空格的字面文本，不是 Impor 表达式。这里的规则是：
            # {…} 内容能按 Impor 表达式解析才算插值；解析失败就整段退化为
            # 字面文本（保留花括号）。这样 Tk 字体描述符不需要改写成
            # \{Segoe UI\}，也不会再把 {Segoe UI} 当变量而报“变量 Segoe 未定义”。
            parts = []
            exprs = []
            from .lexer import tokenize as _tk
            for kind, payload in t.value:
                if kind == "expr":
                    try:
                        sp = Parser(_tk(payload + "\n"))
                        sub = sp.expr()
                        # 关键：expr() 只吃一条表达式。"{Segoe UI}" 里
                        # expr() 会解析出 Segoe，把 UI 留在原地，旧代码
                        # 直接忽略残留，于是花括号被悄悄吃掉。这里要求
                        # 除换行/EOF 外不能有残留，否则按字面文本处理。
                        while sp.peek().type in (TOK_NEWLINE, TOK_DEDENT):
                            sp.consume()
                        if sp.peek().type != TOK_EOF:
                            raise ImporSyntaxError("插值段不是完整表达式", 1, 1)
                    except ImporSyntaxError:
                        # 不是合法表达式：把这一段的 {payload} 原样还给文本
                        parts.append(("text", "{" + payload + "}"))
                        continue
                    parts.append(("expr", payload))
                    exprs.append(sub)
                else:
                    parts.append((kind, payload))
            if not exprs:
                text = "".join(p for k, p in parts if k == "text")
                return Str(unescape_impor(text), ln, cl)
            node = FStr(parts, ln, cl)
            node.exprs = exprs
            return node
        if t.type == TOK_KEY and t.value == "true":
            self.consume()
            return Bool(True, t.line, t.col)
        if t.type == TOK_KEY and t.value == "false":
            self.consume()
            return Bool(False, t.line, t.col)
        # v2.18：空值字面量 none / nil / null
        if t.type == TOK_KEY and t.value in ("none", "nil", "null"):
            self.consume()
            return Null(t.line, t.col)
        # v2.18：this → self 别名；v3.7.2 改为软关键字，只有 this. 才按 self 解析，
        # 裸 this 可作普通变量。
        if (t.type in (TOK_ID, TOK_KEY) and t.value == "this"
                and self.peek(1).type == TOK_OP and self.peek(1).value == "."):
            self.consume()
            node = Var("self", t.line, t.col)
            while self._is_op(("(", "[", ".")):
                if self._is_op("("):
                    args = self._parse_call_args()
                    node = Call(node, args, t.line, t.col)
                elif self._is_op("["):
                    ln, cl = self._peek_ln_col()
                    node = self._parse_index_or_slice(node, ln, cl)
                else:
                    ln, cl = self._peek_ln_col()
                    self.consume()
                    attr = self.expect(TOK_ID).value
                    node = AttrGet(node, attr, ln, cl)
            return node

        if t.type == TOK_ID:
            name = self.consume().value
            node = Var(name, t.line, t.col)
            while self._is_op(("(", "[", ".")):
                if self._is_op("("):
                    args = self._parse_call_args()
                    node = Call(node, args, t.line, t.col)
                elif self._is_op("["):
                    ln, cl = self._peek_ln_col()
                    node = self._parse_index_or_slice(node, ln, cl)
                else:
                    ln, cl = self._peek_ln_col()
                    self.consume()
                    attr = self.expect(TOK_ID).value
                    node = self._enum_attr(node, attr, ln, cl)
            return node

        if t.type == TOK_OP and t.value == "(":
            self.consume()
            e = self.expr()
            self.expect(TOK_OP, ")")
            return self._postfix(e)

        if t.type == TOK_OP and t.value == "[":
            ln, cl = t.line, t.col
            self.consume()
            items = []
            self._skip_layout()
            while not self._is_op("]"):
                items.append(self.expr())
                self._skip_layout()
                nxt = self.peek()
                if nxt.type == TOK_KEY and nxt.value == "for":
                    raise ImporSyntaxError(
                        "列表推导式尚未实现（v3.9 计划）", nxt.line, nxt.col,
                        self.filename, hint_for("stmt_start"))
                if self._is_op(","):
                    self.consume()
                    self._skip_layout()
            self.expect(TOK_OP, "]")
            return self._postfix(ListLit(items, ln, cl))

        if t.type == TOK_OP and t.value == "{":
            ln, cl = t.line, t.col
            self.consume()
            kv = []
            self._skip_layout()
            while not self._is_op("}"):
                k = self.expr()
                self._skip_layout()
                self.expect(TOK_OP, ":")
                self._skip_layout()
                v = self.expr()
                kv.append((k, v))
                self._skip_layout()
                nxt = self.peek()
                if nxt.type == TOK_KEY and nxt.value == "for":
                    raise ImporSyntaxError(
                        "字典推导式尚未实现（v3.9 计划）", nxt.line, nxt.col,
                        self.filename, hint_for("stmt_start"))
                if self._is_op(","):
                    self.consume()
                    self._skip_layout()
            self.expect(TOK_OP, "}")
            return self._postfix(DictLit(kv, ln, cl))

        if t.type in (TOK_NEWLINE, TOK_DEDENT, TOK_EOF):
            raise ImporSyntaxError("表达式缺失（该处需要一个值或表达式）", t.line, t.col, self.filename, hint_for("expr_missing"))
        raise ImporSyntaxError(f"无法解析的记号 {t.value!r}", t.line, t.col, self.filename, hint_for("stmt_start"))

    # ---------- 语句 ----------
    def _take_docs(self):
        """v3.5：收集紧邻下一条语句的 `##` 文档注释（连续多行合并，保留换行）。"""
        docs = []
        while self.peek().type == TOK_DOC:
            docs.append(self.consume().value)
        return docs

    def _stmt_with_doc(self):
        """解析一条语句，并把紧邻其前的文档注释挂到 node.doc（不参与三端分发）。"""
        docs = self._take_docs()
        while self.peek().type == TOK_NEWLINE:  # 文档注释后可能夹空行
            self.consume()
        node = self.stmt()
        if docs:
            try:
                node.doc = "\n".join(docs)
            except (AttributeError, TypeError):
                pass
        return node

    def block(self):
        st = []
        while self.peek().type not in (TOK_DEDENT, TOK_EOF):
            if self.peek().type in (TOK_NEWLINE, TOK_INDENT):
                self.consume()
                continue
            if self._is_op(";"):
                self.consume()
                continue
            if self.peek().type == TOK_KEY and self.peek().value in ("endwhile", "endfor"):
                break
            st.append(self._stmt_with_doc())
        return st

    def _quick_block(self):
        """v3.4：同一行的快捷块体，支持 `;` 分隔的多条语句：if x: a(); b()"""
        st = [self._stmt_with_doc()]
        while self._is_op(";"):
            self.consume()
            if self.peek().type in (TOK_NEWLINE, TOK_DEDENT, TOK_EOF) or self._is_op("}"):
                break
            st.append(self._stmt_with_doc())
        return st

    def _parse_block(self):
        """v2.10 代码块（三种形式，向后兼容）：
        1. 大括号块（新标准）：if x > 0 { print(x) }，块内缩进被忽略
        2. quick 单行块：if x > 0 print(x)（块体仅一条语句，省略大括号）
        3. 旧缩进块（兼容）：if x > 0\n    print(x)
        """
        if self._is_op("{"):
            bln, bcl = self._peek_ln_col()
            self.consume()
            self._blk_brace = True
            return self._brace_block(bln)
        if self.peek().type == TOK_NEWLINE:
            self.consume()
            # v2.18：`{` 单独一行也算大括号块（省略缩进）
            if self._is_op("{"):
                bln, bcl = self._peek_ln_col()
                self.consume()
                self._blk_brace = True
                return self._brace_block(bln)
            self._blk_brace = False
            self.expect(TOK_INDENT)
            bd = self.block()
            self.expect(TOK_DEDENT)
            return bd
        # quick 单行：同一行剩余内容作为语句块体（v3.4 支持 ; 分隔多条）
        self._blk_brace = False
        return self._quick_block()

    def _reject_defer_control(self, body, ln, cl):
        """defer 体是退出时执行的清理块，不能 return/break/continue 到外层。"""
        stack = list(body or [])
        while stack:
            s = stack.pop()
            if isinstance(s, (Def, ClassDef, ExceptionDef)):
                continue
            if isinstance(s, (Return, Break, Continue)):
                raise ImporSyntaxError(
                    "defer 体内不能使用 return / break / continue",
                    getattr(s, "lineno", ln), cl, self.filename,
                    hint_for("stmt_start"))
            if isinstance(s, Block):
                stack.extend(s.stmts)
            elif isinstance(s, If):
                stack.extend(s.body)
                for _, eb in s.elseifs:
                    stack.extend(eb)
                if s.elseb:
                    stack.extend(s.elseb)
            elif isinstance(s, (While, For)):
                stack.extend(s.body)
            elif isinstance(s, TryCatch):
                stack.extend(s.body)
                stack.extend(s.catch_body)
                if s.finally_body:
                    stack.extend(s.finally_body)

    def _enum_const(self, expr, name, member, ln, cl):
        """enum 显式值只接受整数字面量（含 + / - 号），保证自增可静态计算。"""
        if isinstance(expr, Num) and type(expr.val) is int:
            return expr.val
        if isinstance(expr, UnaryOp) and isinstance(expr.child, Num) \
                and type(expr.child.val) is int and expr.op in ("+", "-"):
            return expr.child.val if expr.op == "+" else -expr.child.val
        raise ImporSyntaxError(
            f"enum {name} 成员 {member!r} 的值必须是整数字面量",
            ln, cl, self.filename, hint_for("stmt_start"))

    def _parse_enum_member(self, ename, seen, ln, cl):
        tok = self.expect(TOK_ID)
        member = tok.value
        if member in seen:
            raise ImporSyntaxError(
                f"enum {ename} 成员 {member!r} 重复声明",
                tok.line, tok.col, self.filename, hint_for("stmt_start"))
        fields = []
        if self._is_op("("):
            # 3.2.1 带载荷变体：Ok(value) / Point(x, y)
            self.consume()
            while not self._is_op(")"):
                if self.peek().type == TOK_EOF:
                    raise ImporSyntaxError(
                        f"enum {ename}.{member} 的载荷字段缺少 ) 闭合",
                        tok.line, tok.col, self.filename, hint_for("unclosed_block"))
                fld = self.expect(TOK_ID).value
                if fld in fields:
                    raise ImporSyntaxError(
                        f"enum {ename}.{member} 的载荷字段 {fld!r} 重复",
                        tok.line, tok.col, self.filename, hint_for("stmt_start"))
                fields.append(fld)
                if self._is_op(":"):
                    # 可选字段类型标注，当前仅用于文档；载荷本身动态。
                    self.consume()
                    self._skip_type_annotation()
                if self._is_op(","):
                    self.consume()
            self.expect(TOK_OP, ")")
        expr = None
        if self._is_op("="):
            if fields:
                raise ImporSyntaxError(
                    f"带载荷的 enum 成员 {ename}.{member} 不能指定整数值",
                    tok.line, tok.col, self.filename, hint_for("stmt_start"))
            self.consume()
            expr = self.expr()
        return member, expr, fields, tok.line, tok.col

    def _parse_enum(self, t):
        """enum 声明 → 整型常量或带载荷 ADT（v3.8 / v3.2.1）。

        无载荷（兼容 3.1）：
            enum Color { RED, GREEN = 5, BLUE }
        带载荷：
            enum Result { Ok(value), Err(message) }
            enum Option { Some(value), None }

        无载荷变体脱糖为 `__enum_类型_成员` 整型常量；带载荷变体脱糖为
        `__adt_类型_成员(字段...)` 构造函数，返回
        `{"__adt": "类型.成员", "字段": 值}`。因此解释器、C 后端和自举
        编译器仍共享普通变量/字典语义。
        """
        ln, cl = t.line, t.col
        self.consume()  # enum
        ename = self.expect(TOK_ID).value
        self._opt_colon()

        brace = False
        if self._is_op("{"):
            brace = True
            self.consume()
        elif self.peek().type == TOK_NEWLINE:
            self.consume()
            if self._is_op("{"):
                brace = True
                self.consume()
            else:
                self.expect(TOK_INDENT)
        else:
            raise ImporSyntaxError(
                "enum 需要大括号块或缩进块", ln, cl, self.filename,
                hint_for("stmt_start"))

        members = []
        seen = set()
        auto = 0
        closed = False
        while True:
            if brace and self._is_op("}"):
                self.consume()
                closed = True
                break
            if not brace and self.peek().type == TOK_DEDENT:
                self.consume()
                closed = True
                break
            if self.peek().type in (TOK_NEWLINE, TOK_INDENT, TOK_DEDENT):
                self.consume()
                continue
            if self._is_op(";") or self._is_op(","):
                self.consume()
                continue
            if self.peek().type == TOK_EOF:
                break
            member, expr, fields, mln, mcl = self._parse_enum_member(ename, seen, ln, cl)
            value = auto if expr is None else self._enum_const(expr, ename, member, mln, mcl)
            seen.add(member)
            members.append((member, value, fields, mln, mcl))
            auto = value + 1

        if not closed:
            raise ImporSyntaxError(
                ("enum 缺少 } 闭合" if brace else "enum 缺少缩进块结束"),
                ln, cl, self.filename, hint_for("unclosed_block"))
        if not members:
            raise ImporSyntaxError(
                f"enum {ename} 至少需要一个成员", ln, cl, self.filename,
                hint_for("stmt_start"))

        has_payload = any(fields for (_m, _v, fields, _mln, _mcl) in members)
        mapping = {}
        stmts = []
        for member, value, fields, mln, mcl in members:
            vname = "__enum_%s_%s" % (ename, member)
            mapping[member] = vname
            tag = "%s.%s" % (ename, member)
            if has_payload:
                if fields:
                    cname = "__adt_%s_%s" % (ename, member)
                    mapping[member] = cname
                    body = [Return(
                        DictLit(
                            [(Str("__adt", mln, mcl), Str(tag, mln, mcl))] +
                            [(Str(f, mln, mcl), Var(f, mln, mcl)) for f in fields],
                            mln, mcl),
                        mln, mcl)]
                    stmt = Def(cname, list(fields), body, mln, mcl)
                    stmt.is_async = False
                    stmt.is_adt = True
                    stmt.is_enum = True
                    stmt.enum_type = ename
                    stmt.enum_member = member
                    stmt.payload_fields = list(fields)
                    stmt.visibility = "public"
                else:
                    stmt = Assign(
                        vname,
                        DictLit([(Str("__adt", mln, mcl), Str(tag, mln, mcl))], mln, mcl),
                        "global", mln, mcl)
                    stmt.is_enum = True
                    stmt.enum_type = ename
                    stmt.enum_member = member
                    stmt.is_adt = True
                    stmt.payload_fields = []
            else:
                stmt = Assign(vname, Num(value, mln, mcl), "global", mln, mcl)
                stmt.is_enum = True
                stmt.enum_type = ename
                stmt.enum_member = member
            stmts.append(stmt)
        self._enum_members[ename] = mapping
        self._enum_order[ename] = list(mapping.keys())
        if has_payload:
            self._adt_types[ename] = {m: list(f) for (m, _v, f, _ln, _cl) in members}
        return Block(stmts, ln, cl)

    def _enum_attr(self, node, attr, ln, cl):
        """把 `枚举.成员` 改写为脱糖变量/构造器；非枚举保持普通属性访问。"""
        if isinstance(node, Var) and node.name in self._enum_members:
            mapping = self._enum_members[node.name]
            vname = mapping.get(attr)
            if vname is None:
                raise ImporSyntaxError(
                    f"enum {node.name} 没有成员 {attr!r}",
                    ln, cl, self.filename, hint_for("attr"))
            return Var(vname, node.lineno, node.col)
        return AttrGet(node, attr, ln, cl)

    def _parse_struct(self, t):
        """struct 声明 → ClassDef + 自动 __init__（v3.7）。

        语法（字段必须带默认值，字段名即构造参数名）：
            struct Point { var x = 0; var y = 0 }
            struct Point
                var x = 0
                var y = 0
        生成的 __init__ 等价于：
            def __init__(x, y)
                set self.x = x
                set self.y = y
        """
        ln, cl = t.line, t.col
        self.consume()  # struct
        name = self.expect(TOK_ID).value
        self._opt_colon()
        body = self._parse_block()

        fields = []
        for s in body:
            if not isinstance(s, Assign):
                raise ImporSyntaxError(
                    "struct 体内只能声明字段（var 字段名 = 默认值）",
                    getattr(s, "lineno", ln), getattr(s, "col", cl),
                    self.filename, hint_for("stmt_start"))
            if s.name in fields:
                raise ImporSyntaxError(
                    f"struct {name} 字段 {s.name!r} 重复声明",
                    s.lineno, s.col, self.filename, hint_for("stmt_start"))
            fields.append(s.name)
        if not fields:
            raise ImporSyntaxError(
                f"struct {name} 至少需要一个字段",
                ln, cl, self.filename, hint_for("stmt_start"))

        init_body = []
        for f in fields:
            init_body.append(AttrSet(Var("self", ln, cl), f, Var(f, ln, cl), ln, cl))
        init = Def("__init__", list(fields), init_body, ln, cl)
        cd = ClassDef(name, None, list(body) + [init], ln, cl)
        cd.is_struct = True
        cd.struct_fields = list(fields)
        return cd

    def _brace_block(self, bln=0):
        """大括号块体：跳过缩进/换行 token，解析语句直到 } 闭合。
        bln：大括号起始行（缺 } 时用于报错定位）。"""
        st = []
        pending_docs = []
        while True:
            pending_docs.extend(self._take_docs())
            t = self.peek()
            if t.type == TOK_OP and t.value == "}":
                self.consume()
                break
            if t.type in (TOK_NEWLINE, TOK_INDENT, TOK_DEDENT):
                self.consume()
                continue
            if t.type == TOK_OP and t.value == ";":
                self.consume()
                continue
            if t.type == TOK_EOF:
                raise ImporSyntaxError(
                    "代码块缺少 } 闭合（检查大括号是否成对）", bln or t.line, t.col,
                    self.filename, hint_for("unclosed_block"))
            node = self.stmt()
            if pending_docs:
                try:
                    node.doc = "\n".join(pending_docs)
                except (AttributeError, TypeError):
                    pass
                pending_docs = []
            st.append(node)
        return st

    def _parse_type_params(self):
        """v4.2：泛型函数声明的类型参数表 `def max<T, U>(...)`。

        语法：`<` 标识符 {`,` 标识符} `>`，只接受无约束类型参数。
        语义是声明期约束、运行期擦除（不做 C 单态化），因此这里只收集名字，
        由 typecheck 用它把注解里的 `T` 放宽成“任意类型”，并在调用点做一致性检查。
        """
        if not self._is_op("<"):
            return []
        self.consume()
        names = []
        while True:
            t = self.peek()
            if t.type != TOK_ID:
                raise ImporSyntaxError(
                    "泛型参数必须是标识符，例如 def max<T>(a: T, b: T) -> T",
                    t.line, t.col, self.filename, hint_for("stmt_start"))
            self.consume()
            if self._is_op(":"):
                raise ImporSyntaxError(
                    "泛型约束（如 <T: int>）尚未实现；v4.2 只支持无约束类型参数",
                    t.line, t.col, self.filename, hint_for("stmt_start"))
            names.append(t.value)
            if self._is_op(","):
                self.consume()
                continue
            break
        if not self._is_op(">"):
            t = self.peek()
            raise ImporSyntaxError(
                "泛型参数表未闭合：缺少 `>`", t.line, t.col,
                self.filename, hint_for("stmt_start"))
        self.consume()
        dup = [n for n in names if names.count(n) > 1]
        if dup:
            raise ImporSyntaxError(
                "泛型参数 %r 重复声明" % dup[0], self.peek().line, self.peek().col,
                self.filename, hint_for("stmt_start"))
        return names

    def _parse_params(self):
        """v4.0：函数参数只接受括号形式 `def f(a, b)`；无括号写法已删除。"""
        params = []
        self._last_param_types = []
        self.expect(TOK_OP, "(")
        self._skip_fill()
        while not self._is_op(")"):
            self._reject_unsupported_param()
            params.append(self._param_name())
            self._reject_unsupported_param()
            self._skip_fill()
            if self._is_op(","):
                self.consume()
                self._skip_fill()
                continue
            if self.peek().type == TOK_ID:  # 省略逗号
                continue
            break
        self._skip_fill()
        self.expect(TOK_OP, ")")
        return params

    def _reject_unsupported_param(self):
        t = self.peek()
        if t.type == TOK_OP and t.value in ("=", "...", "?", "*", "**"):
            name = {"=": "默认参数", "...": "变参", "?": "可选参数",
                    "*": "变参", "**": "关键字变参"}[t.value]
            raise ImporSyntaxError(
                f"{name}尚未实现（v3.x 计划）", t.line, t.col,
                self.filename, hint_for("stmt_start"))

    def _param_name(self):
        name = self.expect(TOK_ID).value
        if self._is_op(":"):
            self.consume()
            self._last_param_types.append(self._skip_type_annotation())
        else:
            self._last_param_types.append("")
        return name

    def _unimplemented(self, t, name):
        raise ImporSyntaxError(
            f"{name} 尚未实现（v3.x 计划）；不再静默接受或执行",
            t.line, t.col, self.filename, hint_for("stmt_start"))

    def _body_has_yield(self, body):
        """6.0：函数体里是否出现 yield（决定这个函数是不是取值序列）。"""
        stack = list(body or [])
        seen = set()
        while stack:
            node = stack.pop()
            if node is None or not hasattr(node, "__dict__"):
                continue
            if id(node) in seen:
                continue
            seen.add(id(node))
            if isinstance(node, YieldNode):
                return True
            for v in vars(node).values():
                if isinstance(v, (list, tuple)):
                    for x in v:
                        if hasattr(x, "__dict__"):
                            stack.append(x)
                elif hasattr(v, "__dict__"):
                    stack.append(v)
        return False

    def stmt(self):
        t = self.peek()

        # 6.0：with 表达式 as 名字 / 块体
        if t.type in (TOK_KEY, TOK_ID) and t.value == "with":
            ln, cl = t.line, t.col
            self.consume()
            expr = self.expr()
            name = None
            if self.peek().type in (TOK_ID, TOK_KEY) and self.peek().value == "as":
                self.consume()
                name = self.expect(TOK_ID).value
            self._opt_colon()
            bd = self._parse_block()
            return WithNode(expr, name, bd, ln, cl)

        # 6.0：yield [表达式]
        if t.type in (TOK_KEY, TOK_ID) and t.value == "yield":
            ln, cl = t.line, t.col
            self.consume()
            if self.peek().type in (TOK_NEWLINE, TOK_DEDENT, TOK_EOF):
                return YieldNode(None, ln, cl)
            return YieldNode(self.expr(), ln, cl)

        # v3.8.4 / v3.11：语义诚实——保留关键字未实现时必须在语法阶段拒绝。
        # defer { ... } 已在 v3.7.8 实现（LIFO 作用域退出执行），必须保留；
        # 但 `defer print("d")` 这类非代码块写法会退化成一次普通调用，必须拒绝。
        # yield 与 with 同样在 UNIMPLEMENTED_KEYWORDS 内，语句位置直接拒绝。
        if t.type in (TOK_KEY, TOK_ID) and t.value == "defer":
            nxt = self.peek(1)
            if not (nxt.type == TOK_OP and nxt.value == "{"):
                raise ImporSyntaxError(
                    "defer 需要块写法 `defer { ... }`；示例：defer { close(f) }（在当前作用域退出时执行，后写先执行）",
                    t.line, t.col, self.filename,
                    "改写为 defer { close(f) }；延迟执行的是整个代码块，不是一次普通函数调用。")
        elif t.type in (TOK_KEY, TOK_ID) and t.value in UNIMPLEMENTED_KEYWORDS:
            self._unimplemented(t, t.value)

        # v4.0.0：裸 print（无括号）是已删除的历史写法。
        # print 是内建标识符而不是关键字；若只走通用表达式，`print "x"` 会被拆成
        # 两条无副作用表达式语句而静默成功（rc=0、零输出），必须在语句位置拦截。
        if t.type == TOK_ID and t.value == "print":
            nxt = self.peek(1)
            if not (nxt.type == TOK_OP and nxt.value == "("):
                raise ImporSyntaxError(
                    "`print` 无括号写法是 v4.0.0 已删除的历史写法",
                    t.line, t.col, self.filename,
                    "改用唯一写法：print(表达式[, 表达式...])；例如 print(\"hello\")。",
                )

        # v2.18：顶层大括号块 `{ ... }`（省略缩进的独立代码块）
        if t.type == TOK_OP and t.value == "{":
            bln, bcl = self._peek_ln_col()
            self.consume()
            bd = self._brace_block(bln)
            return Block(bd, bln)

        # 作用域修饰：nonlocal set / global set（v4.1：`set` 可省略，写法与普通赋值一致）
        if t.type == TOK_KEY and t.value in ("nonlocal", "global"):
            scope = t.value
            ln, cl = t.line, t.col
            self.consume()
            if self.peek().type == TOK_KEY and self.peek().value == "set":
                self.consume()      # 兼容旧写法 nonlocal set x = ...
            vn = self.expect(TOK_ID).value
            self.expect(TOK_OP, "=")
            exp = self.expr()
            return Assign(vn, exp, scope, ln, cl)

        # const / static / readonly 只读常量声明（v2.17/v2.18）；v3.7.2 后两者为软关键字，
        # 只有后接声明名时才按修饰符解析，`static = 1` 仍可作普通赋值。
        if (t.type in (TOK_ID, TOK_KEY) and t.value in ("const", "static", "readonly")
                and self.peek(1).type in (TOK_ID, TOK_KEY)
                and not (self.peek(1).type == TOK_OP and self.peek(1).value == "=")):
            ln, cl = t.line, t.col
            self.consume()
            vn = self.expect(TOK_ID).value
            ann = ""
            if self._is_op(":"):
                self.consume()
                ann = self._skip_type_annotation()
            exp = Null(ln, cl)
            has_init = False
            if self._is_op("="):
                self.consume()
                exp = self.expr()
                has_init = True
            node = Assign(vn, exp, "const", ln, cl)
            node.type_ann = ann
            node.has_init = has_init
            return node

        # var / set 声明（支持 set 对象.属性 = 值 / set 数组[下标] = 值）
        if t.type in (TOK_ID, TOK_KEY) and t.value in ("var", "set"):
            ln, cl = t.line, t.col
            self.consume()
            vn = self.expect(TOK_ID).value
            node = Var(vn, ln, cl)
            ann = ""
            if self._is_op(":"):
                self.consume()
                ann = self._skip_type_annotation()
            if self._is_op("."):
                self.consume()
                attr = self.expect(TOK_ID).value
                if self._is_op("="):
                    self.consume()
                exp = self.expr()
                return AttrSet(Var(vn, ln, cl), attr, exp, ln, cl)
            if self._is_op("["):
                self.consume()
                idx = self.expr()
                self.expect(TOK_OP, "]")
                if self._is_op("="):
                    self.consume()
                exp = self.expr()
                return IndexSet(Var(vn, ln, cl), idx, exp, ln, cl)
            # v3.4：初始化可省略（var x / var x: int），未初始化即空值
            exp = Null(ln, cl)
            has_init = False
            if self._is_op("="):
                self.consume()
                exp = self.expr()
                has_init = True
            # v2.10 作用域规范：var 声明局部；set 就近更新（闭包内修改外层变量）
            node = Assign(vn, exp, 'update' if t.value == "set" else 'local', ln, cl)
            node.type_ann = ann
            node.has_init = has_init
            return node

        # v3.7.8：defer 软关键字。只有明确的块引导（{ / : / 换行+缩进）才按延迟块解析，
        # `var defer = 1`、`defer()` 仍可作普通标识符。
        if (t.type in (TOK_ID, TOK_KEY) and t.value == "defer"
                and ((self.peek(1).type == TOK_OP and self.peek(1).value in ("{", ":"))
                     or (self.peek(1).type == TOK_NEWLINE
                         and self.peek(2).type == TOK_INDENT))):
            ln, cl = t.line, t.col
            self.consume()
            if self._is_op(":"):
                self.consume()
            body = self._parse_block()
            self._reject_defer_control(body, ln, cl)
            return Defer(body, ln, cl)

        if t.type == TOK_KEY and t.value == "exception":
            ln, cl = t.line, t.col
            self.consume()
            exc_name = self.expect(TOK_ID).value
            return ExceptionDef(exc_name, ln, cl)

        if t.type == TOK_KEY and t.value == "raise":
            ln, cl = t.line, t.col
            self.consume()
            nxt = self.peek()
            # 5.17.1：raise 后面必须是异常类型名。原先写 raise 1 只会得到
            # "期望ID，得到 1"，读者不知道自己错在"语法"还是"语义"，容易误以为
            # 是 catch 写坏了。这里直接说清楚它要什么。
            if not (nxt.type in (TOK_ID, TOK_KEY) and self.peek(1).type == TOK_OP
                    and self.peek(1).value == "("):
                raise ImporSyntaxError(
                    "raise 后面要写「异常类型(消息)」，例如 raise 我的错误(\"出事了\")；"
                    "不能直接抛数字或字符串——那样 catch 分不清是哪一类错误",
                    nxt.line, nxt.col, self.filename, hint_for("expect"))
            exc_typename = self.expect(TOK_ID).value
            self.expect(TOK_OP, "(")
            msg_expr = self.expr()
            cause_expr = None
            if self._is_op(",") and self.peek(1).type == TOK_KEY and self.peek(1).value == "from":
                self.consume()  # ,
                self.consume()  # from
                cause_expr = self.expr()
            self.expect(TOK_OP, ")")
            if cause_expr is None and self._is_key("from"):
                self.consume()
                cause_expr = self.expr()
            return Raise(exc_typename, msg_expr, ln, cause_expr, cl)

        # match 是软关键字（不占用普通标识符）：只有语句位置出现才作模式匹配
        if t.type in (TOK_ID, TOK_KEY) and t.value in ("match", "switch"):
            return self._parse_match()

        if t.type == TOK_KEY and t.value == "exit":
            ln, cl = t.line, t.col
            self.consume()
            # v3.8.1：exit(code) 作为带退出码的内建调用；裸 exit 仍是结束脚本语句。
            if self._is_op("("):
                args = self._parse_call_args()
                return ExprStmt(Call(Var("exit", ln, cl), args, ln, cl), ln, cl)
            return ExitScript(ln)

        if t.type == TOK_KEY and t.value == "cls":
            n = ClsOut(t.line)
            self.consume()
            return n

        if t.type == TOK_KEY and t.value == "break":
            n = Break(t.line)
            self.consume()
            return n

        if t.type == TOK_KEY and t.value == "continue":
            n = Continue(t.line)
            self.consume()
            return n

        if t.type == TOK_KEY and t.value == "if":
            ln, cl = t.line, t.col
            self.consume()
            cond = self.expr()
            self._opt_colon()
            bd = self._parse_block()
            eif_list = []
            # 5.17.3：允许 `}` 换行后再写 elif / else（原来只认同一行的 `} elif {`）
            while self._peek_continuation(("elseif", "elif")):
                eln, cl = self._peek_ln_col()
                self.consume()
                ec = self.expr()
                self._opt_colon()
                ebd = self._parse_block()
                eif_list.append((ec, ebd))
            elsbd = []
            if self._peek_continuation("else"):
                self.consume()
                self._opt_colon()
                elsbd = self._parse_block()
            return If(cond, bd, eif_list, elsbd, ln, cl)

        if t.type == TOK_KEY and t.value == "while":
            ln, cl = t.line, t.col
            self.consume()
            cond = self.expr()
            self._opt_colon()
            bd = self._parse_block()
            return While(cond, bd, ln, cl)

        if t.type in (TOK_ID, TOK_KEY) and t.value in ("for", "repeat"):
            ln, cl = t.line, t.col
            self.consume()
            # v2.18：repeat N { } 按次数重复（等价 for __r in range(N)）
            if t.value == "repeat":
                count = self.expr()
                self._opt_colon()
                bd = self._parse_block()
                return For("__r", Call(Var("range", ln, cl), [count], ln, cl), bd, ln, cl)
            var = self.expect(TOK_ID).value
            self.expect(TOK_KEY, "in")
            ite = self.expr()
            self._opt_colon()
            bd = self._parse_block()
            return For(var, ite, bd, ln, cl)

        if (t.type in (TOK_ID, TOK_KEY) and t.value == "async"
                and self.peek(1).type in (TOK_ID, TOK_KEY)
                and self.peek(1).value == "def"):
            ln, cl = t.line, t.col
            self.consume()
            if not (self.peek().type in (TOK_ID, TOK_KEY)
                    and self.peek().value == "def"):
                raise ImporSyntaxError(
                    "async 只能修饰函数声明（async def 名称(...)）",
                    ln, cl, self.filename, hint_for("stmt_start"))
            self.consume()  # def
            name = self.expect(TOK_ID).value
            tparams = self._parse_type_params()
            params = self._parse_params()
            ptypes = list(getattr(self, "_last_param_types", []))
            ret_type = ""
            if self._is_op("->"):
                self.consume()
                ret_type = self._skip_type_annotation()
            self._opt_colon()
            bd = self._parse_block()
            node = Def(name, params, bd, ln, cl)
            node.param_types = ptypes
            node.ret_type = ret_type
            node.type_params = tparams
            node.is_async = True
            node.has_yield = self._body_has_yield(bd)
            return node

        if t.type in (TOK_ID, TOK_KEY) and t.value == "def":
            ln, cl = t.line, t.col
            self.consume()
            name = self.expect(TOK_ID).value
            tparams = self._parse_type_params()
            params = self._parse_params()
            ptypes = list(getattr(self, "_last_param_types", []))
            ret_type = ""
            if self._is_op("->"):  # v7.3：返回类型进入 AST，供类型检查
                self.consume()
                ret_type = self._skip_type_annotation()
            self._opt_colon()
            bodyless = False
            if self.peek().type == TOK_NEWLINE and self.peek(1).type != TOK_INDENT:
                # 6.0：无块体的 def 是抽象声明（只有 interface 成员和 abstract 方法能这么写）
                self.consume()
                bd = []
                bodyless = True
            else:
                bd = self._parse_block()
            node = Def(name, params, bd, ln, cl)
            node.param_types = ptypes
            node.ret_type = ret_type
            node.type_params = tparams
            node.is_abstract = bodyless
            node.has_yield = self._body_has_yield(bd)
            return node

        if t.type == TOK_KEY and t.value == "return":
            ln, cl = t.line, t.col
            self.consume()
            if self.peek().type in (TOK_NEWLINE, TOK_DEDENT, TOK_EOF):
                return Return(None, ln, cl)
            e = self.expr()
            return Return(e, ln, cl)

        # v2.18：预留关键字（已保留为关键字，语义后续版本实现）
        if t.type == TOK_KEY and t.value == "until":
            raise ImporSyntaxError(
                f"关键字 {t.value!r} 已保留（v2.18 预留，语义将在后续版本实现）",
                t.line, t.col, self.filename, hint_for("stmt_start"))

        if t.type == TOK_KEY and t.value == "import":
            return self._parse_import()

        if t.type == TOK_KEY and t.value == "from":
            return self._parse_from_import()

        if t.type == TOK_KEY and t.value == "use":
            # v2.12 use 模块：把模块全部导出符号注入当前作用域（便捷星导入）
            # Igame 补丁：同时允许 use(模块名) 的括号写法
            ln, cl = t.line, t.col
            self.consume()
            _paren = False
            if self._is_op("("):
                self.consume()
                _paren = True
                self._skip_fill()
            mod = self._parse_dotted_name()
            if _paren:
                self._skip_fill()
                self.expect(TOK_OP, ")")
            self._opt_colon()
            return FromImportNode(mod, 0, [], True, ln, cl)

        if t.type == TOK_KEY and t.value == "export":
            return self._parse_export()

        if t.type == TOK_KEY and t.value == "assert":
            ln, cl = t.line, t.col
            col = t.col
            self.consume()
            cond = self.expr()
            self._opt_colon()
            return AssertNode(cond, ln, col)

        if t.type == TOK_KEY and t.value == "try":
            ln, cl = t.line, t.col
            self.consume()
            self._opt_colon()
            trybd = self._parse_block()
            self._skip_fill()
            self.expect(TOK_KEY, "catch")
            # 5.17.3：一个 try 可以挂多个 catch，按书写顺序匹配（原来只认一个）。
            # 第一个 catch 仍由上面的 expect 保证必须存在，语义与旧版一致。
            handlers = []
            while True:
                et, ev = self._parse_catch_head()
                self._opt_colon()
                catchbd = self._parse_block()
                handlers.append((et, ev, catchbd))
                self._skip_fill()
                if not self._is_key("catch"):
                    break
                self.consume()
            finallybd = []
            if self._peek_continuation("finally"):
                self.consume()
                self._opt_colon()
                finallybd = self._parse_block()
            et0, ev0, cb0 = handlers[0]
            node = TryCatch(trybd, et0, ev0, cb0, finallybd, ln, cl)
            # handlers 保持完整列表；其它后端只读 err_type/catch_body，即第一个 catch，
            # 行为与 5.17.2 完全一致（多 catch 的解释器语义见 visit_TryCatch）。
            node.handlers = handlers
            return node

        # 5.18.0（系统语言 S2）：raw 块——裸内存操作的唯一合法边界。
        # 同为软关键字，只认 `raw {`，不增加关键字总量。
        # 语义：块内允许 alloc/peek*/poke*/memzero/memcpy；块外一律编译期拒绝，
        # 让"能直接改内存"这件事在源码里一眼可见、可 grep、可审计。
        if t.type == TOK_ID and t.value == "raw" \
                and self.peek(1).type == TOK_OP and self.peek(1).value == "{":
            self.consume()                      # raw
            bln, bcl = self._peek_ln_col()
            self.consume()                      # {
            body = self._brace_block(bln)
            blk = Block(body, t.line, t.col)
            blk.is_raw = True
            return blk

        # v3.7：struct 是“显式字段记录”的语法糖：字段仍按声明顺序初始化，
        # 构造参数即字段名（struct Point { var x = 0 var y = 0 } → new Point(3, 4)）。
        # 作为软关键字识别，不改变关键字总量；只认 `struct 名字 {` / `struct 名字` 换行。
        if t.type == TOK_ID and t.value == "struct" and self.peek(1).type == TOK_ID:
            return self._parse_struct(t)

        # v3.8：enum 同为软关键字，只认 `enum 名字 {` / `enum 名字:` 换行，
        # 避免把名为 enum 的普通函数调用（enum foo()）误判成声明。
        if t.type == TOK_ID and t.value == "enum" and self.peek(1).type == TOK_ID:
            nxt = self.peek(2)
            if (nxt.type == TOK_OP and nxt.value in ("{", ":")) or nxt.type == TOK_NEWLINE:
                return self._parse_enum(t)

        # static / readonly 仅在变量声明位置有 const 别名语义；方法/类修饰位置未实现，直接拒绝。
        if t.type in (TOK_ID, TOK_KEY) and t.value in ("static", "readonly"):
            self._unimplemented(t, t.value + "（仅支持变量声明 static x = 1 / readonly x = 1）")

        # v5.3：修饰符与结构别名；v6.0：可见性 / 抽象 / 密封 / 覆写全部落地
        if t.type in (TOK_ID, TOK_KEY) and t.value in ("public", "private", "protected", "abstract",
                                             "final", "sealed", "override"):
            mod = t.value
            mln, mcl = t.line, t.col
            self.consume()
            if self.peek().type in (TOK_NEWLINE, TOK_EOF):
                raise ImporSyntaxError(
                    f"{mod} 后面必须跟声明（class / def / 字段）",
                    mln, mcl, self.filename, hint_for("stmt_start"))
            node = self.stmt()
            if mod in ("public", "private", "protected"):
                if not isinstance(node, (Def, ClassDef, Assign, AttrSet)):
                    raise ImporSyntaxError(
                        f"{mod} 只能修饰类、方法或字段，不能修饰这条语句",
                        mln, mcl, self.filename, hint_for("stmt_start"))
                try:
                    node.visibility = mod
                except Exception:
                    pass
            if mod in ("static", "readonly"):
                try:
                    node.is_static = True
                except Exception:
                    pass
            if mod == "readonly":
                try:
                    node.is_readonly = True
                    if getattr(node, "scope", "") == "local":
                        node.scope = "const"
                except Exception:
                    pass
            if mod == "abstract":
                if not isinstance(node, (Def, ClassDef)):
                    raise ImporSyntaxError(
                        "abstract 只能修饰类或方法",
                        mln, mcl, self.filename, hint_for("stmt_start"))
                try:
                    node.is_abstract = True
                except Exception:
                    pass
            if mod == "sealed":
                if not isinstance(node, ClassDef):
                    raise ImporSyntaxError(
                        "sealed 只能修饰类（sealed class 名称）",
                        mln, mcl, self.filename, hint_for("stmt_start"))
                node.is_sealed = True
            if mod == "override":
                if not isinstance(node, Def):
                    raise ImporSyntaxError(
                        "override 只能修饰方法（override def 名称(...)）",
                        mln, mcl, self.filename, hint_for("stmt_start"))
                node.is_override = True
            return node

        if t.type in (TOK_ID, TOK_KEY) and t.value in ("interface", "record", "namespace"):
            ln, cl = t.line, t.col
            kind = t.value
            if kind == "record":
                t.value = "struct"
                node = self._parse_struct(t)
                t.value = kind
                return node
            self.consume()
            cn = self.expect(TOK_ID).value
            bn = None
            if kind == "interface" and self._is_op("("):
                self.consume(); self._skip_fill(); bn = self.expect(TOK_ID).value; self._skip_fill(); self.expect(TOK_OP, ")")
            elif self.peek().type in (TOK_ID, TOK_KEY) and self.peek().value == "extends":
                self.consume(); bn = self.expect(TOK_ID).value
            impls = []
            if self.peek().type in (TOK_ID, TOK_KEY) and self.peek().value == "implements":
                self.consume()
                while True:
                    impls.append(self.expect(TOK_ID).value)
                    if self._is_op(","):
                        self.consume(); continue
                    break
            self._opt_colon()
            bd = self._parse_block()
            node = ClassDef(cn, bn, bd, ln, cl, impls)
            if kind == "interface":
                node.is_interface = True
                for st in bd:
                    if isinstance(st, Def):
                        st.is_abstract = True
            else:
                node.is_namespace = True
            return node

        if t.type == TOK_KEY and t.value == "class":
            ln, cl = t.line, t.col
            self.consume()
            cn = self.expect(TOK_ID).value
            bn = None
            if self._is_op("("):
                self.consume()
                self._skip_fill()
                bn = self.expect(TOK_ID).value
                self._skip_fill()
                self.expect(TOK_OP, ")")
            elif self.peek().type in (TOK_ID, TOK_KEY) and self.peek().value == "extends":
                # v3.4：class A extends B { }
                self.consume()
                bn = self.expect(TOK_ID).value
            impls = []
            if self.peek().type in (TOK_ID, TOK_KEY) and self.peek().value == "implements":
                self.consume()
                while True:
                    impls.append(self.expect(TOK_ID).value)
                    if self._is_op(","):
                        self.consume(); continue
                    break
            self._opt_colon()
            bd = self._parse_block()
            return ClassDef(cn, bn, bd, ln, cl, impls)

        # 表达式语句：赋值 / 复合赋值 / 调用
        expr_node = self.expr()

        if self._is_op("="):
            self.consume()
            rhs = self.expr()
            if isinstance(expr_node, Var):
                return Assign(expr_node.name, rhs, 'update', expr_node.lineno, expr_node.col)
            if isinstance(expr_node, IndexGet):
                return IndexSet(expr_node.container, expr_node.idx, rhs, expr_node.lineno, expr_node.col)
            if isinstance(expr_node, AttrGet):
                return AttrSet(expr_node.obj_expr, expr_node.attr_name, rhs, expr_node.lineno, expr_node.col)
            raise ImporSyntaxError("不支持该左值赋值（赋值左侧必须是变量、下标或属性）", expr_node.lineno, expr_node.col, self.filename, hint_for("lvalue"))

        if self._is_op(("+=", "-=", "*=", "/=", "%=")):
            op = self.consume().value
            rhs = self.expr()
            if isinstance(expr_node, Var):
                return CompoundAssign(expr_node.name, op, rhs, 'local', expr_node.lineno, expr_node.col)
            if isinstance(expr_node, IndexGet):
                return IndexSet(expr_node.container, expr_node.idx,
                                BinOp(expr_node, op[0], rhs, expr_node.lineno, expr_node.col), expr_node.lineno, expr_node.col)
            if isinstance(expr_node, AttrGet):
                return AttrSet(expr_node.obj_expr, expr_node.attr_name,
                               BinOp(expr_node, op[0], rhs, expr_node.lineno, expr_node.col), expr_node.lineno, expr_node.col)
            raise ImporSyntaxError("不支持该左值复合赋值", expr_node.lineno, expr_node.col, self.filename, hint_for("lvalue"))

        if isinstance(expr_node, Call):
            return expr_node
        # v2.9 裸表达式语句：任何表达式可独立成行（求值丢弃；函数末行隐式返回）
        return ExprStmt(expr_node, expr_node.lineno, expr_node.col)

        raise ImporSyntaxError(f"无法开始的语句 {t.value!r}", t.line, t.col, self.filename, hint_for("stmt_start"))

    def _parse_import(self):
        ln, cl = self._peek_ln_col()
        self.expect(TOK_KEY, "import")
        t = self.peek()

        if t.type == TOK_ID and t.value == "important" and self.peek(1).type == TOK_OP and self.peek(1).value == ".":
            self.consume()  # important
            self.consume()  # .
            mod = self._parse_dotted_name()
            alias = None
            if self._is_key("as"):
                self.consume()
                alias = self.expect(TOK_ID).value
            return ImportNode(mod, alias, True, ln, cl)

        mod = self._parse_dotted_name()
        alias = None
        if self._is_key("as"):
            self.consume()
            alias = self.expect(TOK_ID).value
        return ImportNode(mod, alias, False, ln, cl)

    def _parse_dotted_name(self):
        parts = [self.expect(TOK_ID).value]
        while self._is_op("."):
            self.consume()
            parts.append(self.expect(TOK_ID).value)
        return ".".join(parts)

    def _parse_from_import(self):
        """from [.  ..] 模块 import 名字 [as 别名], ... | from 模块 import *"""
        ln, cl = self._peek_ln_col()
        self.expect(TOK_KEY, "from")
        rel_level = 0
        # v3.4：`..` 现在是一个完整 token（区间运算符），相对导入要按两级父目录计
        while True:
            if self._is_op(".."):
                self.consume()
                rel_level += 2
            elif self._is_op("."):
                self.consume()
                rel_level += 1
            else:
                break
        if self.peek().type == TOK_ID:
            mod = self._parse_dotted_name()
        else:
            if rel_level == 0:
                raise ImporSyntaxError("from 后需要模块名", ln, cl, self.filename, hint_for("expect"))
            mod = ""
        self.expect(TOK_KEY, "import")
        if self._is_op("*"):
            self.consume()
            return FromImportNode(mod, rel_level, [], True, ln, cl)
        names = []
        while True:
            name = self.expect(TOK_ID).value
            alias = None
            if self._is_key("as"):
                self.consume()
                alias = self.expect(TOK_ID).value
            names.append((name, alias))
            if self._is_op(","):
                self.consume()
                continue
            break
        return FromImportNode(mod, rel_level, names, False, ln, cl)

    def _parse_export(self):
        """export 名字 | export 名字1, 名字2 | export { 名字1, 名字2 }"""
        ln, cl = self._peek_ln_col()
        self.expect(TOK_KEY, "export")
        t = self.peek()
        if t.type in (TOK_ID, TOK_KEY) and t.value == "def":
            ln, cl = t.line, t.col
            self.consume()
            name = self.expect(TOK_ID).value
            tparams = self._parse_type_params()
            params = self._parse_params()
            ptypes = list(getattr(self, "_last_param_types", []))
            ret_type = ""
            if self._is_op("->"):
                self.consume()
                ret_type = self._skip_type_annotation()
            self._opt_colon()
            bd = self._parse_block()
            node = Def(name, params, bd, ln, cl)
            node.param_types = ptypes
            node.ret_type = ret_type
            node.type_params = tparams
            node.exported = True
            return node
        names = []
        if self._is_op("{"):
            self.consume()
            while True:
                names.append(self.expect(TOK_ID).value)
                if self._is_op(","):
                    self.consume()
                    continue
                break
            self.expect(TOK_OP, "}")
        else:
            names.append(self.expect(TOK_ID).value)
            while self._is_op(","):
                self.consume()
                names.append(self.expect(TOK_ID).value)
        return ExportNode(names, ln, cl)

    def _parse_match(self):
        """match 表达式:
            case 模式:
                语句
        ...
        模式：字面量（数字/字符串/布尔）| _ 通配符 | 名字（绑定任意值）。
        """
        _t0 = self.consume(); ln, cl = _t0.line, _t0.col  # match
        subject = self.expr()
        self._opt_colon()
        in_brace = False  # v2.10：match x { case ... } 大括号形式
        if self._is_op("{"):
            self.consume()
            in_brace = True
        else:
            self.expect(TOK_NEWLINE)
            self.expect(TOK_INDENT)
        cases = []
        elseb = None
        while True:
            t = self.peek()
            if in_brace and t.type in (TOK_NEWLINE, TOK_INDENT, TOK_DEDENT):
                self.consume()
                continue
            if in_brace and t.type == TOK_OP and t.value == "}":
                self.consume()
                break
            if t.type == TOK_DEDENT:
                break
            if (t.type in (TOK_ID, TOK_KEY) and t.value == "case"):
                self.consume()
                pattern = self._parse_pattern()
                self._opt_colon()
                body = self._parse_block()
                cases.append((pattern, body))
                continue
            # 兜底分支：else: / default:（必须位于最后一个分支）
            if (t.type == TOK_KEY and t.value == "else") or \
               (t.type in (TOK_ID, TOK_KEY) and t.value == "default"):
                self.consume()
                self._opt_colon()
                elseb = self._parse_block()
                break
            raise ImporSyntaxError("match 块内需要 case 分支", t.line, t.col, self.filename, hint_for("stmt_start"))
        if not in_brace:
            self.expect(TOK_DEDENT)
        else:
            # else/default 分支 break 后仍需闭合 match 的大括号（跳过换行/缩进残留）
            while self.peek().type in (TOK_NEWLINE, TOK_INDENT, TOK_DEDENT):
                self.consume()
            self.expect(TOK_OP, "}")
        return MatchNode(subject, cases, ln, elseb, cl)

    def _parse_pattern(self):
        t = self.peek()
        if t.type == TOK_ID:
            # v3.8：case Color.RED —— 枚举成员作为整型常量模式（不是绑定变量）
            if t.value in self._enum_members and self.peek(1).type == TOK_OP \
                    and self.peek(1).value == ".":
                ename = t.value
                self.consume()  # Color
                self.consume()  # .
                mt = self.expect(TOK_ID)
                vname = self._enum_members[ename].get(mt.value)
                if vname is None:
                    raise ImporSyntaxError(
                        f"enum {ename} 没有成员 {mt.value!r}",
                        mt.line, mt.col, self.filename, hint_for("attr"))
                adt = self._adt_types.get(ename)
                if adt is None:
                    return Var(vname, mt.line, mt.col)
                # 3.2.1 带载荷 ADT：Type.Member(a, b)；不带括号则只匹配标签。
                fields = list(adt.get(mt.value) or [])
                binds = [None] * len(fields)
                if self._is_op("("):
                    self.consume()
                    binds = []
                    while not self._is_op(")"):
                        if self.peek().type == TOK_EOF:
                            raise ImporSyntaxError(
                                f"模式 {ename}.{mt.value} 缺少 ) 闭合",
                                mt.line, mt.col, self.filename, hint_for("unclosed_block"))
                        bt = self.expect(TOK_ID).value
                        binds.append(None if bt == "_" else bt)
                        if self._is_op(","):
                            self.consume()
                    self.expect(TOK_OP, ")")
                    if len(binds) != len(fields):
                        raise ImporSyntaxError(
                            "模式 %s.%s 需要 %d 个字段绑定，给了 %d 个" % (
                                ename, mt.value, len(fields), len(binds)),
                            mt.line, mt.col, self.filename, hint_for("stmt_start"))
                return AdtPattern(ename, mt.value, binds, mt.line, mt.col, fields)
            self.consume()
            if t.value == "_":
                return BindingPattern(None, t.line, t.col)
            return BindingPattern(t.value, t.line, t.col)
        if t.type in (TOK_NUM, TOK_STR):
            self.consume()
            return Num(t.value, t.line, t.col) if t.type == TOK_NUM else Str(t.value, t.line, t.col)
        if t.type == TOK_KEY and t.value in ("true", "false"):
            self.consume()
            return Bool(t.value == "true", t.line, t.col)
        if self._is_op("-"):
            self.consume()
            num = self.expect(TOK_NUM)
            return UnaryOp("-", Num(num.value, num.line, num.col), num.line, num.col)
        raise ImporSyntaxError(f"不支持的匹配模式 {t.value!r}", t.line, t.col, self.filename, hint_for("stmt_start"))

    def program(self):
        st = []
        while self.peek().type != TOK_EOF:
            if self.peek().type in (TOK_NEWLINE, TOK_DEDENT):
                self.consume()
                continue
            if self._is_op(";"):  # v3.4：分号可作语句分隔（多余分号直接忽略）
                self.consume()
                continue
            st.append(self._stmt_with_doc())
        return Block(st, 0)
