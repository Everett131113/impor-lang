# apps/impor_todo — 真实页面：表单 + 列表 + 局部刷新（v5.14.0）

5.13 的 `impor_browser_dom` 只证明了「能读 DOM、能收事件」；这个应用是一个真正的页面交互闭环：
**表单提交、多条列表渲染、单块局部刷新、删除同步**，状态与数据都在 Impor 侧，页面只是视图。

- 页面：`index.html`，纯 HTML/CSS/JS，无框架；只有一段删除按钮的事件委托胶水。
- 驱动：`todo.impor`，纯 .impor。
- 通道：`std/browser.impor` → `std/ui` → WebView2 宿主命名管道。

## 怎么跑

```powershell
cd "C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
python Impor.py run apps\impor_todo\todo.impor
```

跑完打印 6 条 PASS，截图落在 `C:\TempShots\impor_todo.png`（已归档为 `_shot.png`）。

跑之前清一下残留宿主：

```powershell
Get-CimInstance Win32_Process -Filter "Name='msedgewebview2.exe'" |
  Where-Object { $_.CommandLine -like '*Impor 5.2.0*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
```

## 它验证了什么

| # | 能力 | 实测结果 |
|---|------|----------|
| 1 | 初始列表渲染 | DOM `li.item` = 2 |
| 2 | 表单提交：读回输入值 → Impor 入模 → 局部刷新 | 列表 3 条，最后一条读回 `去图书馆还书` |
| 3 | 非空校验：空白提交被拦下，条目数不变 | 仍 3 条，拦截计数 1 |
| 4 | 删除：事件委托回传下标 → Impor 出模 → 局部刷新 | 剩 2 条 |
| 5 | 模型与 DOM 一致 | `交作业\|去图书馆还书` |

局部刷新只重绘 `#task-list` 与 `#status` 两块，不整页重载；截图里 `#log` 是 Impor 写回的执行轨迹。

## 这一轮补的 std 能力

`std/ui.impor` 新增 `value(c, sel, v)`：写输入框的 `.value`。原来的 `text()` 写的是 `textContent`，对 `<input>` 不会同步到表单值，这是第一版跑通后定位到的坑。

## 边界（照实写）

- 列表项只做纯文本，未做 HTML 转义；当前演示条目是中文/数字，不涉及 `<>&`。
- 事件回传只带选择器与值；多选复杂表单的取值仍走 `br.read_value` 逐个读回。
