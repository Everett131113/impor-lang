# -*- coding: utf-8 -*-
"""原生 x64 后端：容器（list）与 mark-sweep GC 端到端回归测试。

锁定三件事：
1. list 内建语义（字面量、索引、赋值、append 扩容、len、嵌套）在原生后端
   与树遍历解释器逐字节一致；
2. 大数组 append 跨多个 64 KiB 堆段后，数据与求和保持正确；
3. 垃圾回收触发时，仍被栈根引用的容器（keep）不被回收——这是 heap_init
   初始化（mark 栈与栈底）的核心回归保护：内存执行入口必须先经初始化跳板。

整条链路不调用任何外部汇编器/链接器/编译器，全部在本进程内存中执行。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from impor.native64 import run_source_in_memory  # noqa: E402
from impor.interpreter import (  # noqa: E402
    Interpreter, strip_header, parse_source)


def interpreter_stdout(src):
    """以解释器运行源码，返回与原生 stdout 对齐的字节（每行末尾换行）。"""
    outs = []
    Interpreter(log_cb=lambda t: outs.append(t)).run(
        parse_source(strip_header(src), "t.ip"))
    return "".join(t + "\n" for t in outs).encode()


# 基础容器语义：与解释器对拍
LIST_CASES = {
    "basic": '''
var a = [10, 20, 30]
print(a[0])
print(a[1])
print(a[2])
a[0] = 99
print(a[0])
''',
    "empty_append": '''
var b = []
b.append(5)
b.append(6)
b.append(7)
print(len(b))
print(b[0])
print(b[1])
print(b[2])
''',
    "loop_sum": '''
var nums = [1, 2, 3, 4, 5]
var s = 0
var i = 0
while i < len(nums) {
    s = s + nums[i]
    i = i + 1
}
print(s)
''',
    "nested": '''
var outer = [[1, 2], [3, 4]]
print(outer[0][0])
print(outer[1][1])
''',
    "mixed": '''
var rec = [1, 2, 3]
var t = 0
var k = 0
while k < len(rec) {
    if rec[k] > 1 {
        t = t + rec[k]
    }
    k = k + 1
}
print(t)
''',
}

# 跨段大数组：3000 元素 + 全量求和 + 边界值
BIG_APPEND = '''
var lst = []
var i = 0
while i < 3000 {
    lst.append(i)
    i = i + 1
}
print(len(lst))
var s = 0
var k = 0
while k < len(lst) {
    s = s + lst[k]
    k = k + 1
}
print(s)
print(lst[0])
print(lst[2999])
'''

# GC 存活：50 轮临时 list 制造大量垃圾，keep 必须存活
GARBAGE_LISTS = '''
var keep = [1, 2, 3]
var round = 0
while round < 50 {
    var tmp = []
    var j = 0
    while j < 200 {
        tmp.append(j)
        j = j + 1
    }
    round = round + 1
}
print(keep[0])
print(keep[1])
print(keep[2])
print(round)
'''


def rebuild_source(n):
    """N 轮临时 list 重建，累积内存跨越首个 64 KiB 堆段（N=16 起触发 GC）。"""
    return '''
var keep = [1, 2, 3]
var round = 0
while round < %d {
    var tmp = []
    var j = 0
    while j < 200 {
        tmp.append(j)
        j = j + 1
    }
    round = round + 1
}
print(round)
print(keep[0])
print(keep[1])
print(keep[2])
''' % n


class TestNativeContainerGc(unittest.TestCase):

    def assertNativeMatchesInterpreter(self, src):
        r = run_source_in_memory(src, "t.ip")
        self.assertEqual(r.returncode, 0, "原生执行非零退出: %r" % r.stdout)
        self.assertEqual(r.stdout, interpreter_stdout(src))

    def test_list_cases_parity(self):
        for name, src in LIST_CASES.items():
            with self.subTest(case=name):
                self.assertNativeMatchesInterpreter(src)

    def test_big_append_cross_segments(self):
        self.assertNativeMatchesInterpreter(BIG_APPEND)

    def test_garbage_lists_keep_survives(self):
        self.assertNativeMatchesInterpreter(GARBAGE_LISTS)

    def test_rebuild_across_segment_boundary(self):
        # N=15 段内通过；N=16 累积越过 64 KiB 触发首次 GC；更大 N 反复 GC。
        for n in (15, 16, 17, 30, 50, 100):
            with self.subTest(rounds=n):
                self.assertNativeMatchesInterpreter(rebuild_source(n))


if __name__ == "__main__":
    unittest.main()
