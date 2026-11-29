# apps/impor_browser_dom — 前端「能读 DOM + 能跑事件循环」（v5.13.0）

这一版补的是前端最短路径的最后一块：**不是「能不能写页面」，而是「Impor 能不能读回页面的状态、能不能持续收到页面事件」**。

- 页面：`index.html`，纯 HTML/CSS/JS，没有任何 Impor 专用框架。
- 驱动：`read_dom.impor`，纯 .impor。
- 通道：`std/browser.impor`（新模块）→ `std/ui` → WebView2 宿主的命名管道。

页面里只多了一行东西：`std/browser.impor` 注入的代理 `window.__imp`（一个 IIFE）。宿主本身、页面协议都没改：宿主仍然是「管道里来一行，就 `ExecuteScriptAsync` 一行」。

## 怎么跑

```powershell
cd "C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
python Impor.py run apps\impor_browser_dom\read_dom.impor
```

跑完会打印 6 条 PASS，并在 `C:\TempShots\impor_browser_dom.png` 留一张宿主截图（10 秒后自动截）。

跑之前最好清一下可能残留的宿主：

```powershell
Get-Process impor_webview_host -ErrorAction SilentlyContinue | Stop-Process -Force
```

## 它验证了什么

| # | 能力 | 实测结果 |
|---|------|----------|
| 1 | 读文本 `read_text("#title")` | `这张卡片的标题会被 Impor 读回去` |
| 2 | 读属性 `read_attr("#badge","data-n")` | `7` |
| 3 | 数节点 `count("li.item")` | `3` |
| 4 | 读子 HTML `read_html("#badge")` | `等级 ` |
| 5 | 页面侧事件循环：页内 `setInterval` 数数，值变就推事件 | `0→1→2→3`（Impor 侧 `tick()` 收到） |
| 6 | Impor 侧分发：`click` → `routes["#btn"]` → 处理函数真的被调 | `收到 1 个事件` |

截图里 `#log` 那两行是 Impor 自己写回去的，等于「读回来 → 判断 → 写回去」整条闭环都通了。

## API（`std/browser.impor`）

```impor
import std.browser as br

var c = br.connect("我的管道名", 8000)      # 连宿主 + 注入代理（会等页面导航完成）
br.read_text(c, "#title", 1200)             # 读 textContent
br.read_attr(c, "#badge", "data-n", 1000)   # 读属性
br.read_html(c, "#badge", 1000)             # 读 innerHTML
br.read_value(c, "#input", 1000)            # 读表单 value
br.count(c, "li.item", 1000)                # 数节点

br.every(c, "#counter", 120)                # 页面侧定时器：文本变了就推 {k:'ev',sel,ev:'change',v}
br.on(c, "#btn", "click")                   # 注册 DOM 事件
br.click(c, "#btn")                         # 让页面自己点一下

var e = br.tick(c, 1200)                    # Impor 侧事件循环：取一个事件（先吐缓冲）
br.dispatch(c, {"#btn": on_click, "#counter": on_change}, 900)   # 按 sel 分发给函数
```

## 两个坑（都踩过，别重复）

1. **字符串拼接绝对不能跨行加 `+`。** 这个语言会在行尾把语句截断，`var par = "A"\n + "B"` 里的 `"B"` 会被当成另一条表达式丢掉。表现极其误导：宿主起来了、窗口标题都对，但 `--pipe` 参数根本没传进去，于是永远连不上管道。要么写成一行，要么用 `arrappend` + `strjoin` 拼（本模块的 `_agent_js()` 就是后者）。
2. **注入代理要等页面导航完成。** 连上管道就立刻注入，会落到 `about:blank`；页面一导航，代理就没了。`br.connect()` 里做了「反复注入 + 等一句 ack」，最多 6 秒，别把这个循环删了。

另外：宿主截图路径和 `--html` 相对路径都别带中文/空格；`--shot-delay` 要大于脚本自己的等待时间，否则截图还没生成进程就退了。
