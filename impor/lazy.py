# -*- coding: utf-8 -*-
"""启动优化用的惰性导入助手。

编辑器冷启动时最贵的一段是 import：诊断、符号索引、项目文件、各种对话框
加起来接近 100ms，但打开窗口这一刻一个都用不到。于是把它们换成"占位符"，
第一次真正被访问时才导入并转交给真实对象，之后 sys.modules 已缓存，开销可忽略。

用法::

    from .lazy import LazyModule, lazy_class, lazy_function

    analyze = lazy_function(".analysis", "analyze")      # 函数转发
    ProjectIndex = lazy_class(".symbol_index", "ProjectIndex")  # 类转发
    filedialog = LazyModule("tkinter.filedialog")        # 模块转发
"""

from importlib import import_module


class LazyModule:
    """模块占位符：首次取属性时才导入真实模块。"""

    __slots__ = ("_name", "_package", "_mod", "_on_load")

    def __init__(self, name, package="impor", on_load=None):
        self._name = name
        self._package = package
        self._mod = None
        self._on_load = on_load

    def _load(self):
        mod = self._mod
        if mod is None:
            mod = import_module(self._name, self._package)
            self._mod = mod
            hook = self._on_load
            if hook is not None:
                hook(mod)
        return mod

    def __getattr__(self, attr):
        # 只转发真实属性；内部槽位不触发导入（copy/pickle 会探这些名字）
        if attr in ("_name", "_package", "_mod", "_on_load"):
            raise AttributeError(attr)
        return getattr(self._load(), attr)

    def __dir__(self):
        return dir(self._load())

    def __repr__(self):
        return "<lazy module %s>" % self._name


def lazy_function(module, attr):
    """函数占位符：调用时才导入模块并转发。"""
    def _call(*args, **kwargs):
        return getattr(import_module(module, "impor"), attr)(*args, **kwargs)

    _call.__name__ = attr
    _call.__qualname__ = attr
    _call.__doc__ = "惰性转发到 %s.%s" % (module, attr)
    return _call


def lazy_class(module, attr):
    """类占位符：构造实例时才导入模块。"""
    def _make(*args, **kwargs):
        return getattr(import_module(module, "impor"), attr)(*args, **kwargs)

    _make.__name__ = attr
    _make.__qualname__ = attr
    _make.__doc__ = "惰性转发到 %s.%s" % (module, attr)
    return _make