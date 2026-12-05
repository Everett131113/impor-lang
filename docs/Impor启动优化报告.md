# Impor 编辑器启动优化报告（5.17.0）

目标：双击桌面图标 → 屏幕上出现窗口的时间尽量短。
原始诉求"优化到 0.001s"在物理上做不到，原因见文末。

## 一、结论先看

| 项目 | 优化前（onefile 单文件版） | 现在（原生启动器 + 先亮窗口） |
| --- | --- | --- |
| 屏幕出现窗口 | 8.8s / 19.1s（两次实测，波动大） | 1.06 ~ 1.39s（中位 1.16s） |
| 编辑器界面可用 | 同上 | 2.45 ~ 3.08s（中位 2.61s） |

测试条件：Windows 10/11 本机（1920×1080，125% 缩放，360 安全卫士常驻），
通过桌面快捷方式启动，5 次取中位数。

## 二、启动阶段耗时（IMPOR_BOOT_TRACE=1 实测）

```
0.297s  import tkinter 完成
0.722s  Tk 根窗口已建          ← tk.Tk() 本身就要 0.42s
0.752s  图标已载入
0.835s  启动界面内容已建好
0.937s  外壳已在屏幕上          ← 从这一步起用户能看到东西
1.760s  import impor.editor 完成
~2.6s   App 界面构建完成、标题切成 · ImporLang
```

时间主要花在三处，且都不在"我们自己的代码"上：

- `tk.Tk()` 建根窗口 ≈ 0.42s（Windows 上建窗口 + 加载字体 + DPI）
- `import impor.editor` ≈ 0.82s（`impor/__init__.py` 的 lexer/parser/interpreter + editor 自身）
- `App.__init__` 建界面 ≈ 0.8s（工具栏、标签页、编辑器、大纲等）

## 三、这次改了什么

1. `launcher/impor_boot.c` → 编译出 `Impor.exe`（135KB 原生启动器）
   直接 `CreateProcessW` 拉起 `pythonw -S launcher/impor_open.py`，不再走 PyInstaller onefile
   每次运行时把 40MB+ 解包到 `%TEMP%\_MEI*` 的老路。
   回滚：桌面快捷方式指回 `Impor编辑器.exe`。
2. `launcher/impor_shell.py`（新）→ 启动外壳
   `pythonw -S`（跳过 site，省 0.4s）先建窗口、先上屏，再在后台线程里 `import impor.editor`，
   主线程 `root.update()` 泵消息，窗口不会假死。加载完把 root 交给 `editor.main(root=...)` 接管。
   回滚：设 `IMPOR_SLOW_BOOT=1`，或删掉该文件让 `impor_open.py` 走旧分支。
3. `impor/splash.py` → 过场默认关闭
   过场本身要 0.9s 建窗 + 0.6s 停留，是旧启动里最大的一块。现在 `IMPOR_SPLASH=1` 才播。
4. `impor/icons.py` → Windows 只设一次默认图标
   原来 40 多个 Toplevel 弹窗每个都重设一次（20–35ms/次）；现在主窗口设一次 + 登记默认值，
   子窗口直接继承。
5. `impor/editor.py` → `main(root=None)` 支持接管外部已建好的 root；新增 `_reveal_shell()`
   先 deiconify + 刷一帧再继续。
6. `impor/editor.py` → `_finish_startup` 拆成 4 段 `_startup_step()`，段间回事件循环
   （`_ensure_bottom` → `_restore_session` → 计时器/自动保存/文件监听 → 插件/更新/UIA/键位）。
7. `impor/editor.py` → 修复 `Minimap.redraw_map` 里 `FLOW_WORDS` 未注入导致的 `NameError`
   （原来每次 `<Configure>` 都写一次 crash.log，单次约 120ms）。
8. `impor/ai_assist.py` → `urllib.request` 改成函数内按需 import
   它在顶层会连带拉起 `email.* / http.client`，约 0.4s。

## 四、启动界面上有什么

`launcher/impor_shell.py` 的 `BootShell`：

- 应用图标（`impor/assets/icons/impor-256.png`，128px 缩放）
- 大标题 `Impor (I++)`、副标题 `I++ Code Studio · v5.17.0`
- 往返扫描的进度条（Canvas 手绘，不占 CPU）
- 阶段文字：`正在初始化 Python 环境` → `正在加载编辑器内核` → `正在准备界面`（带跑动的小点）
- 底部轮播小字（每 2.2s 换一行）：生态 / 工具链 / 作者 / 后台任务说明
- 左下 `ImporLang · Everett131113`，右下实时计时 `0.4s`

整套内容只依赖标准库 + tkinter，构建耗时 ≈ 0.11s。

## 五、怎么复测

```powershell
# 外部计时（出现窗口 / 状态切换），会自己清理进程
.\tools\bench_startup.ps1 -Exe ".\Impor.exe" -WorkDir (Get-Location).Path -Runs 5 -WinName "Impor (I++)"

# 内部阶段打点
$env:IMPOR_BOOT_TRACE="1"; .\Impor.exe
Get-Content "$env:TEMP\impor-boot-trace.txt"

# 冒烟（不弹窗，跑完退出）
$env:IMPOR_EDITOR_SMOKE="1"; D:\编程软件\python3.11\python.exe -S launcher\impor_open.py
```

冒烟实测：`SMOKE PASS: new-tab,save-readback,recovery,encoding-roundtrip,after-chain,diagnostics`，exit=0。

## 六、为什么 0.001s 做不到

- `tk.Tk()` 单是建一个空窗口就要 ≈ 0.32–0.42s；
- `pythonw -S -c pass`（什么都不干）空启动 ≈ 0.17–0.2s，普通 `pythonw` ≈ 0.58s；
- Windows 桌面合成（DWM）每帧最少 16ms，窗口从"已创建"到"真正画在屏幕上"还要一两帧。

也就是说，在这台机器上，任何一个 Tk 应用"从点击到看见窗口"的下限就在 0.5s 附近，
1ms 属于连原生 C 程序开机自启都达不到的量级。
本次实际收益：8.8–19s → 1.1s 左右，快了约 10 倍以上。

## 七、还能再快的地方（未做，按需）

- 把 `impor/__init__.py`（lexer/parser/interpreter，约 0.7s）改成惰性导入，
  编辑器启动时只加载语法高亮需要的那部分 —— 预计再省 0.3–0.5s，但要动包结构。
- 启动外壳改用原生 C 窗口（不 import tkinter），可省掉 0.15s 的 tkinter 导入 +
  0.42s 的 `tk.Tk()`，但等于重写一套界面代码，收益 0.5s。
- `impor/editor.py` 里 `App.__init__` 的工具栏构建仍是同步的，可继续拆分。