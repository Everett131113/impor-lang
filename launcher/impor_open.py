# -*- coding: utf-8 -*-
"""Impor 编辑器桥接入口：把命令行里的文件交给图形编辑器打开。

用法（由 Impor编辑器.exe 调用，也可自己 test）：
    python launcher\\impor_open.py                 # 打开空白编辑器
    python launcher\\impor_open.py 脚本.impor       # 打开编辑器并载入该文件
    python launcher\\impor_open.py a.impor b.impor  # 逐个打开多个文件（拖放多选）

设计要点：不复制 impor.editor.main() 的逻辑，只在 App 构造完成后挂一个钩子，
这样编辑器主体升级时这里不需要跟着改。
"""
import os
import sys


def _find_root():
    """本文件在 <根>\\launcher\\ 下，根目录以 Impor.py 是否存在为准。"""
    here = os.path.dirname(os.path.abspath(__file__))
    up = os.path.dirname(here)
    if os.path.isfile(os.path.join(up, "Impor.py")):
        return up
    return up


ROOT = _find_root()
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _drag_files(argv):
    """只挑真正存在的文件参数；其它开关参数忽略。"""
    out = []
    for a in argv:
        if not a:
            continue
        if os.path.isfile(a):
            out.append(os.path.abspath(a))
    return out


def _patch_open_on_start(files):
    """给 App 挂上「构造完就打开这些文件」的钩子。"""
    from impor import editor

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


def main():
    files = _drag_files(sys.argv[1:])

    # 工作目录对齐到 Impor 根，避免相对路径的资源找不到
    try:
        os.chdir(ROOT)
    except OSError:
        pass

    # 5.16.1：走快速启动（先亮窗口，再加载编辑器内核）。
    # 注意用同目录的 impor_shell（不 import impor 包），否则光包初始化就要 0.7s。
    # 老路径用 IMPOR_SLOW_BOOT=1 保留，排查启动问题时可以对照。
    try:
        import impor_shell
        return impor_shell.main(files)
    except Exception as exc:
        print("Impor 启动提示：快速启动不可用（%s），改用普通启动。" % (exc,),
              file=sys.stderr)

    if files:
        try:
            _patch_open_on_start(files)
        except Exception as exc:  # 钩子失败也要能打开编辑器，不能因此起不来
            print("Impor 启动提示：文件打开钩子安装失败（%s），仍会打开编辑器。" % (exc,),
                  file=sys.stderr)

    from impor import editor
    return editor.main()


if __name__ == "__main__":
    sys.exit(main() or 0)
