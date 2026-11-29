# -*- coding: utf-8 -*-
import sys, os, subprocess
t = r"C:\Users\41482\AppData\Local\Temp\n64c"
sys.path.insert(0, t)
from naive_ref import NaiveEmitter

def add(a, b):
    return ("call", a, "add", b) if False else None

program = {
 "funcs": [
   {"name": "add", "params": ["x", "y"], "body": [
       ("binop", "s", "+", "x", "y"),
       ("return", "s"),
   ]},
   {"name": "__main", "params": [], "body": [
       ("const", "a", 10),
       ("const", "b", 20),
       ("binop", "c", "+", "a", "b"),
       ("print", "c"),                       # 30
       ("binop", "d", "*", "c", "a"),
       ("print", "d"),                       # 300
       # if
       ("binop", "cond", ">", "c", "a"),
       ("jfalse", "cond", "Lelse"),
       ("const", "t1", 111),
       ("print", "t1"),
       ("jump", "Lend"),
       ("label", "Lelse"),
       ("const", "t2", 222),
       ("print", "t2"),
       ("label", "Lend"),
       # while 累加 1..5
       ("const", "i", 1),
       ("const", "sum", 0),
       ("label", "Lloop"),
       ("binop", "guard", "<=", "i", "const5"),
       ("jfalse", "guard", "Ldone"),
       ("binop", "sum", "+", "sum", "i"),
       ("binop", "i", "+", "i", "const1"),
       ("jump", "Lloop"),
       ("label", "Ldone"),
       ("print", "sum"),                     # 15
       # 函数调用
       ("call", "r", "add", "a", "b"),
       ("print", "r"),                       # 30
       ("const", "const5", 5),
       ("const", "const1", 1),
   ]},
 ]
}

# 注意：const5/const1 在循环之后才定义，调整顺序：把它们移到循环前
main = program["funcs"][1]
body = main["body"]
# 重新构造 main，把常量声明提前
newbody = [x for x in body if x[0] == "const" and x[1] in ("const5", "const1")]
rest = [x for x in body if not (x[0] == "const" and x[1] in ("const5", "const1"))]
# 插入到第一个 const 之后
insert_at = 3
main["body"] = rest[:insert_at] + newbody + rest[insert_at:]

exe = os.path.join(t, "naive_test.exe")
open(exe, "wb").write(NaiveEmitter(program).emit())
try:
    r = subprocess.run([exe], capture_output=True, timeout=15)
    print("rc", r.returncode)
    print("OUT:\n" + r.stdout.decode("utf-8", "replace"))
    if r.stderr:
        print("ERR:", r.stderr.decode("utf-8", "replace"))
except subprocess.TimeoutExpired:
    print("HANG")
