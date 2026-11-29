# -*- coding: utf-8 -*-
"""T2-3 对拍用程序集合（NaiveProgram 数据）。"""

FULL = {
 "funcs": [
   {"name": "add", "params": ["x", "y"], "body": [
       ("binop", "s", "+", "x", "y"),
       ("return", "s"),
   ]},
   {"name": "__main", "params": [], "body": [
       ("const", "a", 10),
       ("const", "b", 20),
       ("const", "const5", 5),
       ("const", "const1", 1),
       ("binop", "c", "+", "a", "b"),
       ("print", "c"),
       ("binop", "d", "*", "c", "a"),
       ("print", "d"),
       ("binop", "cond", ">", "c", "a"),
       ("jfalse", "cond", "Lelse"),
       ("const", "t1", 111),
       ("print", "t1"),
       ("jump", "Lend"),
       ("label", "Lelse"),
       ("const", "t2", 222),
       ("print", "t2"),
       ("label", "Lend"),
       ("const", "i", 1),
       ("const", "sum", 0),
       ("label", "Lloop"),
       ("binop", "guard", "<=", "i", "const5"),
       ("jfalse", "guard", "Ldone"),
       ("binop", "sum", "+", "sum", "i"),
       ("binop", "i", "+", "i", "const1"),
       ("jump", "Lloop"),
       ("label", "Ldone"),
       ("print", "sum"),
       ("call", "r", "add", "a", "b"),
       ("print", "r"),
   ]},
 ]
}

MIN42 = {"funcs": [
  {"name": "__main", "params": [], "body": [
      ("const", "a", 42),
      ("print", "a"),
  ]},
]}

# 字符串常量 + 字符串槽（验证 lea_rip 路径）
STRDEMO = {"funcs": [
  {"name": "__main", "params": [], "body": [
      ("const", "msg", "hello"),
      ("const", "n", 7),
      ("print", "n"),
  ]},
]}
