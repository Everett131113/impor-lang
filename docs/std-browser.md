# `std/browser`：把 DOM 读回来，并让事件循环跑起来

v5.11 的 `std/ui` 只能「写」：管道里来一行，宿主 `ExecuteScriptAsync` 出去，返回值丢掉。
v5.13.0 补了读的那一半，不改宿主协议、不装框架——页面里多一个 IIFE 代理 `window.__imp`。

## 1. 数据怎么走

```
Impor                                 宿主（WebView2）                    页面
br.read_text(c,"#title")  ──一行 JS──▶ ExecuteScriptAsync ──▶ __imp.evalQ(1, "…textContent")
                                        ▲                               │
                     {k:'ret',id:1,v:'…'} ◀── postMessage ◀─────────────┘
```

- `connect(pipe, timeout)` 连管道，然后**反复**注入代理直到收到一句 `{k:'agent'}`（最多 6 秒）。
  必须这么做：页面还在导航时注入会落到 `about:blank`，导航一完成代理就没了。
- 每次读操作带自增 id；`_ask` 轮询管道，收到同 id 的 `ret` 就返回，其它消息（事件）先塞进模块内队列。
- `exec` 侧的求值用 `(0,eval)(code)`，异常也会回一行 `{k:'ret',id,err}`，不会静默超时。

## 2. API

```impor
import std.browser as br

var c = br.connect("impor_browser_dom", 8000)   # 连宿主 + 装代理；失败返回 -1

br.read_text(c, "#title", 1200)                 # textContent
br.read_attr(c, "#badge", "data-n", 1000)       # getAttribute
br.read_html(c, "#badge", 1000)                 # innerHTML
br.read_value(c, "#input", 1000)                # 表单 value
br.count(c, "li.item", 1000)                    # querySelectorAll().length

br.every(c, "#counter", 120)                    # 页面侧 setInterval：文本变了推 {k:'ev',sel,ev:'change',v}
br.on(c, "#btn", "click")                       # 注册 DOM 事件
br.click(c, "#btn")                             # 让页面自己点一下
br.eval_js? → 直接用 std.ui.eval_js(c, "…")     # 一次性任意 JS（拿不到返回值）

var e = br.tick(c, 1200)                        # Impor 侧事件循环：取一个事件
br.dispatch(c, {"#btn": on_click, "#counter": on_change}, 900)   # 按 sel 分发
```

`tick()` 先吐缓冲里攒下的事件，再去管道取；`dispatch()` 取到事件后用 `sel` 在 routes 里查函数并调用，
返回事件本身（`json.get(e,"sel")` / `json.get(e,"v")`）。

## 3. 实例：`apps/impor_browser_dom`

```powershell
cd "C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
Get-Process impor_webview_host -ErrorAction SilentlyContinue | Stop-Process -Force
python Impor.py run apps\impor_browser_dom\read_dom.impor
```

6 条验收（**实测 6/6 PASS**）：读标题、读 `data-n`=7、数 `li.item`=3、读 innerHTML、
页内计数器变化 `0→1→2→3`、click 分发到处理函数。截图落在 `C:\TempShots\impor_browser_dom.png`，
仓库内留一份 `apps/impor_browser_dom/_shot.png`。

## 4. 三个坑（都踩过）

1. **字符串拼接不能跨行加 `+`。** `var par = "A"` 换行 `+ "B"` 时，后段会被当成独立表达式丢掉。
   症状极具误导性：宿主起来了、窗口标题也对，但 `--pipe` 压根没传进去，于是永远连不上管道。
   要么写成一行，要么 `arrappend` + `strjoin` 拼（`std/browser.impor` 的 `_agent_js()` 就是这么写的）。
2. **注入要等导航完成**（见上）。删掉 `connect()` 里的重试循环就会退回「读什么都空」。
3. **截图路径与 `--html` 相对路径都别带中文/空格**；`--shot-delay` 必须大于脚本自己的等待时间，
   否则进程先退，截图根本没生成。
