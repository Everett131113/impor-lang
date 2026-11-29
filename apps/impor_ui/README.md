# apps/impor_ui — 用纯 .impor 操作页面 DOM

## 跑起来

```
python Impor.py run apps/impor_ui/demo.impor
```

3 秒后 `C:\TempShots\impor_ui_dom.png` 会生成（截图证据），窗口自动关掉。

## 它做了什么

1. 用 `ffi_call` 调 `ShellExecuteW` 起 `bindings/webview2/impor_webview_host.exe`（带 `--pipe`）
2. `std.ui.connect` 连管道
3. 下发 4 条写 DOM 命令：`text` / `html` / `add_class` / `css`
4. 装 `click` 监听，再用注入的 JS 点一下按钮，验证事件能回到 Impor
5. 宿主 4 秒后自动截图退出

页面文件 `index.html` 里**没有一行 Impor 专用 JS** —— 宿主把管道里每一行直接 `ExecuteScriptAsync`。

## 关键坑（都踩过，别再踩）

| 坑 | 现象 | 解法 |
| --- | --- | --- |
| 连上就写 | `ipc.write_line` 永久阻塞 | 宿主接受连接后还要建窗口/加载页面，读循环没起来。`ui.connect` 现在会**等宿主先吐第一行**再返回 |
| 反复短超时重连 | 连接把自己锁死，永远连不上 | 服务端实例数是 1，只调**一次** `ipc.open`，超时给 6000ms |
| ffi 失败返回 -1 | `-1` 变成 `4294967295`，`c <= 0` 判不出来 | 用 `ui.valid(c)`（1..4096 才算有效句柄） |
| `sleep()` 单位 | 写 `sleep(300)` 睡 300 **秒** | 它是秒，不是毫秒：`sleep(0.3)` |
| 页面消息被再包一层 | 回传 `{"k":"ev"}` 变成了 `"{\"k\":\"ev\"}"` | `on()` 直接发**对象**；`poll_event` 也兼容双层解析 |
| 截图路径含中文 | 宿主静默退出、不产生 PNG、管道也不打印 | 截图路径用 ASCII（如 `C:\TempShots\xxx.png`），存好再拷进项目目录 |
| `poll` 失败 | 返回 `4294967295`，`k < n` 变死循环 | 拿到 n 先夹：`>= 100000` 视为 0 |
| `.impor/ffi_allow.json` | `FFIAccessError: shell32.dll 不在允许清单内` | 清单要登记 `shell32.dll`/`kernel32.dll`/`user32.dll`/`impor_bind_ipc.dll` |

## 能做什么 / 不能做什么

能：

- 改文本、改 HTML、设属性、加/删 class、改样式、删节点、追加纯文本
- 装事件监听，事件以 `{k:"ev",sel,ev}` 回传
- `eval_js` 执行任意 JS（高级口子）

不能：

- **读**页面值（`ExecuteScriptAsync` 不返回结果）——要值就让页面 `postMessage` 回来
- 在浏览器/WASM 里用（这是 WebView2 通道；WASM 版见 `docs/wasm-dom-plan.md`）
