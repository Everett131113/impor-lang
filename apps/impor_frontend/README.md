# apps/impor_frontend — 持久化 · 批量表单 · 虚拟列表 · 属性/样式/事件覆盖（v5.14.0）

在 `impor_todo` 的「表单 + 列表 + 局部刷新」闭环之上，补前端 A 级缺口：
**状态写 localStorage 并在启动时恢复**、**多个输入框一次批量读回**、**大数据列表只渲染当前可视窗口**，以及第二批 **常用属性 / 内联样式 / 显示隐藏 / 禁用态 / 事件载荷覆盖**。状态、校验、分页模型全在 Impor 侧，页面只是视图。

- 页面：`index.html`（批次一）、`cover.html`（批次二），纯 HTML/CSS，无框架。
- 驱动：`app.impor`（真宿主演示）、`cover.impor`（属性/样式/事件真机核对）+ `selftest.impor`（无头纯逻辑验收），均为纯 `.impor`。
- 通道：`std/browser.impor` → `std/ui` → WebView2 宿主命名管道。

## 怎么跑

```powershell
cd "C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"

# 无头：虚拟列表切片 / 分页 / 页码夹取 / 状态 JSON 回环（12 条）
python Impor.py run apps\impor_frontend\selftest.impor

# 真机：起 WebView2 宿主，跑持久化 + 批量表单 + 虚拟列表三项核对
$env:IMPOR_FFI_ALLOW='kernel32.dll;shell32.dll;impor_bind_ipc.dll'
python Impor.py run apps\impor_frontend\app.impor

# 真机：属性 / 样式 / 显示隐藏 / 禁用态 / 事件载荷覆盖逐项写→读回比对（15 条）
python Impor.py run apps\impor_frontend\cover.impor
```

真机跑完打印 3 条 PASS（`app.impor`）或 15 条 PASS（`cover.impor`），截图分别落在 `C:\TempShots\impor_frontend.png`、`C:\TempShots\impor_cover.png`。

## 它验证了什么

| # | 能力 | 实测结果 |
|---|------|----------|
| 1 | 虚拟列表首屏 | 200 条模型，DOM 只渲染当前窗口 5 行 |
| 2 | 批量读表单并入库 | `br.values` 一次读回标题 + 备注，入库后模型 201 条，本屏仍 5 行 |
| 3 | 翻页后仍只渲染窗口 | 下一页窗口切片跟随，本屏 5 行 |
| 4 | 启动状态恢复 | 增删 / 翻页写 `localStorage`；二次启动读回条目数与页码 |
| 5 | 属性写回读 | `innerText` / `placeholder` / `href` / `src` / `class` 写后再从 DOM 读回比对 |
| 6 | 内联样式 / 显隐 / 禁用 | 自定义样式属性写回读；`hide` 置 `display:none`、`show` 清空；`disabled` 布尔置/清 |
| 7 | 存在性与事件载荷 | `exists` 命中 / 未命中；`input` 回传 value，`click` 载荷含 href/src/name/disabled/placeholder |

无头 `selftest.impor` 另覆盖：中段 / 尾部收拢 / 越界 / 负偏移切片，整除 / 有余数 / 空列表页数，页码夹取，起始下标，状态 JSON 回环。

## 这一轮补的 std 能力

- `std/vlist.impor`（新模块）：`window(items, offset, size)`、`page_count(total, size)`、`clamp_page(page, total, size)`、`page_offset(page, size)`，全为不碰 DOM 的纯函数。
- `std/ui.impor`：`toggle_class`、`dataset_set`、`set_checked`、`remove_attr`、`local_set`（值先 JSON 序列化再写 localStorage）、`local_remove`；批次二补 `inner_text`、`placeholder`、`href`、`src`、`disabled(on)`、`show`、`hide`、`focus`、`blur`；`on()` 改 document 级事件委托，载荷补 href/src/name/disabled/placeholder。
- `std/browser.impor`：`read_checked`、`read_dataset(c, sel, name, t)`、`values(c, sels, t)`（一次 evalQ 返回 `{选择器: 值}`）、`load(c, key, t)`（空 / 损坏返回 nil）、`save(c, key, value)`；批次二补 `read_inner_text`、`read_style(c, sel, prop)`、`read_class`、`read_disabled`、`read_href`、`read_src`、`exists`。

## 边界（照实写）

- 列表项只做纯文本，未做 HTML 转义；演示条目是中文 / 数字，不涉及 `<>&`。
- 持久化只存本页 localStorage，不做跨设备同步；刷新恢复依赖 WebView2 同一用户数据目录。
- 虚拟列表只做固定高度的定长窗口切片，尚未做动态行高 / 滚动监听按需加载。
