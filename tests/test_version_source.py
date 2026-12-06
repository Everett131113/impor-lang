# -*- coding: utf-8 -*-
"""版本号单一真源门禁：VERSION 必须与启动器/包/VS Code 清单一致。"""
import json
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestVersionSource(unittest.TestCase):
    def test_version_is_single_source(self):
        with open(os.path.join(ROOT, "VERSION"), encoding="utf-8") as f:
            ver = f.read().strip()
        self.assertTrue(ver)

        from impor.version import __version__ as pkg_ver
        self.assertEqual(pkg_ver, ver)

        with open(os.path.join(ROOT, "vscode-impor", "package.json"), encoding="utf-8") as f:
            ext = json.load(f)
        self.assertEqual(ext["version"], ver)

        with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as f:
            py = f.read()
        self.assertIn('version = { file = ["VERSION"] }', py)
        self.assertNotIn('version = "3.', py)

        # 发布脚本只在仓库开发时存在，不随分发包分发；门禁不能依赖它。
        release = os.path.join(ROOT, "_release3617.py")
        if os.path.exists(release):
            with open(release, encoding="utf-8") as f:
                rel = f.read()
            self.assertIn('open(os.path.join(ROOT, "VERSION")', rel)
            self.assertNotIn('VER = "3.', rel)

    def test_no_derived_drift(self):
        """14 个派生点必须与 VERSION 一致，且禁止出现假版本回退。"""
        import subprocess
        import sys
        tool = os.path.join(ROOT, "tools", "version_sync.py")
        p = subprocess.run([sys.executable, "-X", "utf8", tool, "--check"],
                           capture_output=True, text=True, encoding="utf-8",
                           cwd=ROOT, timeout=180)
        self.assertEqual(p.returncode, 0,
                         "版本口径漂移：\n%s\n%s" % (p.stdout[-3000:], p.stderr[-1500:]))

    def test_no_fake_fallback_version(self):
        """启动器与 version.py 不得硬编码看似真实的版本号。"""
        for rel, bad in ((("Impor.py"), 'return "4.3.2"'),
                         (os.path.join("impor", "version.py"), '_BASE = "4.5.0"')):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
                src = f.read()
            self.assertNotIn(bad, src, "%s 里还有假版本回退 %s" % (rel, bad))


if __name__ == "__main__":
    unittest.main()
