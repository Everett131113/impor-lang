# -*- coding: utf-8 -*-
"""静默失败回归：坏程序必须「非零退出 + 有 stderr」，好程序必须零退出且不刷噪音。

这一组用例锁定一条产品标准：
    任何错误都不允许表现为「什么都不说 + exit 0」。

如果哪天有人把某个 except 改回 pass、把退出码改回 0，这里会先红。
"""
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENTRY = os.path.join(ROOT, "Impor.py")

# (名字, 源码, 期望退出码, 期望 stdout 是否为空, 期望 stderr 是否为空)
CASES = [
    ("ok_hello", 'print("你好")\n', 0, False, True),
    ("ok_math", "var a = 2 + 3 * 4\nprint(a)\n", 0, False, True),
    ("ok_try", 'exception 我的错\ntry\n    raise 我的错("boom")\ncatch err\n'
               '    print("接住:", err.msg)\n', 0, False, True),
    ("ok_exit0", 'print("正常结束")\nexit(0)\n', 0, False, True),
    ("err_undef", "print(没有这个变量)\n", 1, True, False),
    ("err_syntax", "var x = 1 +\n", 2, True, False),
    ("err_div0", "var a = 1\nvar b = 0\nprint(a / b)\n", 1, True, False),
    ("err_index", "var a = [1, 2]\nprint(a[9])\n", 1, True, False),
    ("err_attr", "class 点\n    init(x)\n        set self.x = x\n\n"
                 "var p = new 点(1)\nprint(p.y)\n", 1, True, False),
    ("err_type", 'print(1 + "a")\n', 1, True, False),
    ("err_assert", "assert 1 == 2\n", 1, True, False),
    ("err_raise", 'exception 我的错\nraise 我的错("没人接")\n', 1, True, False),
    ("err_import", "import 不存在的模块\n", 1, True, False),
    ("err_const", "readonly x = 1\nx = 2\nprint(x)\n", 1, True, False),
    ("exit3", 'print("走")\nexit(3)\n', 3, False, True),
    # 修饰符无效不是错误，但必须说出来（stderr 非空），不能默默忽略
    ("warn_private", 'private print("x")\n', 0, False, False),
]

# 中途出错时：错误前的输出必须已经出现，错误后的语句绝不能被执行
ABORT_SRC = 'print("第一行")\nprint(没有这个变量)\nprint("第三行")\n'


class SilentFailureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="impor_silent_")
        self.env = dict(os.environ)
        self.env["IMPOR_RUN_NATIVE"] = "0"      # 锁定解释器路径，避免原生缓存干扰
        self.env.pop("IMPOR_SILENT_REPORT", None)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, name, src):
        path = os.path.join(self.tmp, name + ".impor")
        with io.open(path, "w", encoding="utf-8") as f:
            f.write(src)
        return subprocess.run(
            [sys.executable, "-X", "utf8", ENTRY, "run", path],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=self.env, cwd=ROOT, timeout=120,
        )

    def test_matrix(self):
        for name, src, rc, out_empty, err_empty in CASES:
            with self.subTest(case=name):
                p = self._run(name, src)
                self.assertEqual(p.returncode, rc,
                                 "%s 退出码应为 %d，实际 %d；stderr=%r"
                                 % (name, rc, p.returncode, p.stderr[:300]))
                self.assertEqual(not p.stdout.strip(), out_empty,
                                 "%s stdout 空/非空不符：%r" % (name, p.stdout[:200]))
                self.assertEqual(not p.stderr.strip(), err_empty,
                                 "%s stderr 空/非空不符：%r" % (name, p.stderr[:200]))

    def test_error_does_not_abort_silently(self):
        """错误必须带上非零退出码与 stderr，而不是半路无声结束。"""
        p = self._run("abort", ABORT_SRC)
        self.assertNotEqual(p.returncode, 0, "运行时错误却返回 0，这就是静默失败")
        self.assertIn("第一行", p.stdout, "错误之前的输出不该丢")
        self.assertNotIn("第三行", p.stdout, "错误之后的语句不该被执行")
        self.assertTrue(p.stderr.strip(), "运行时错误必须有 stderr 说明")

    def test_clean_run_has_no_noise(self):
        """正常脚本的 stderr 必须干净——反静默不等于到处刷提示。"""
        p = self._run("clean", 'print("只有这一行")\n')
        self.assertEqual(p.returncode, 0)
        self.assertEqual(p.stderr.strip(), "", "正常运行的 stderr 应为空")

    def test_strict_mode_turns_swallow_into_failure(self):
        """IMPOR_STRICT_SILENT=1 时，进程内吞掉的异常应被判为失败。"""
        code = (
            "import sys\n"
            "from impor.observability import note_swallowed, report_in_process\n"
            "try:\n"
            "    raise ValueError('假装内部异常')\n"
            "except ValueError:\n"
            "    note_swallowed('test.area')\n"
            "print('strict=', report_in_process())\n"
        )
        env = dict(self.env)
        env["IMPOR_STRICT_SILENT"] = "1"
        p = subprocess.run([sys.executable, "-X", "utf8", "-c", code],
                           capture_output=True, text=True, encoding="utf-8",
                           env=env, cwd=ROOT, timeout=60)
        self.assertIn("strict= True", p.stdout, "严格模式下 report_in_process 应返回 True")

    def test_audit_tool_passes(self):
        """静态审计工具本身必须通过，否则规则形同虚设。"""
        p = subprocess.run([sys.executable, "-X", "utf8",
                            os.path.join(ROOT, "tools", "silent_audit.py")],
                           capture_output=True, text=True, encoding="utf-8",
                           env=self.env, cwd=ROOT, timeout=120)
        self.assertEqual(p.returncode, 0,
                         "silent_audit 报告了语言核心的静默失败：\n%s\n%s"
                         % (p.stdout[-2000:], p.stderr[-1000:]))


if __name__ == "__main__":
    unittest.main()