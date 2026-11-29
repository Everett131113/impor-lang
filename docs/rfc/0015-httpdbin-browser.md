# RFC 0015 — 生产化后端（httpdbin）与可读 DOM（std.browser）

- 状态：已实现（v5.13.0）
- 影响面：新增 `std.httpdbin`、`std.browser` 两个模块；`std.netbin` 增补 7 个函数；新增示例 `apps/impor_httpbin`、`apps/impor_supervise`、`apps/impor_browser_dom`；`impor/cli.py` 修正原生产物工作目录；**未改动任何关键字/内建/错误码**

## 1. 动机

v5.12.0 之后诚实的结论是：后端「只能内测」——二进制走一条腿（`apps/impor_binhttp`）、并发和 keep-alive 走另一条腿（`std/httpd` 绑死 `bindings/socket` 的 cstr send 与阻塞 accept），中间没有日志、限流、CORS、错误兜底，也没有守护和优雅停机；前端只证明了「能写 DOM」，读不回来。

用户否决了这个降级结论，要求把四件事做完且**只用 `.impor`**。本 RFC 记录取舍。

## 2. 为什么新开 `std.httpdbin` 而不是改 `std/httpd`

`std/httpd` 的传输层是私有函数，绑死 `bindings/socket`；改它要动 C 源，与「源码只用 `.impor`」冲突。`std.httpdbin` 复用 `std/httpd` 的**公开构造器**（`text/html/json_resp/header/router/route/mount/notfound/bad_request`），只把传输层换成 `std.netbin`，路由作者不需要学第二套写法。`std/httpd` 保持原样，老应用不受影响。

## 3. `std.netbin` 的关键增补

- `sgn(n)`：FFI 的 int 返回是无符号的，`-1` 会变成 `4294967295`，导致 `n < 0` 永假、`n > 0` 永真。所有可能失败的返回都过 `sgn`。
- `arm(fd, mask)` / `disarm(fd)` / `can_read(fd)`：`ioctlsocket(FIONBIO)`、手工拼 `fd_set` 的 `select`、`WSAPoll` 在本机全部不可靠；最终用 `WSAEventSelect` + `CreateEventW` + `WaitForSingleObject(h, 0)`，并且 winsock 会顺手把 socket 切成非阻塞。`arm` 里同时开 `TCP_NODELAY`，否则 keep-alive 上单次 `send` 会被拖到 ~330ms。
- `send_text_fast` / `u8len`：`mem.put_text` 逐字节 `memset`（每次 FFI ≈1ms），150 字符的响应头要 141ms。改成把 Impor 字符串当 `cstr` 交给 `send`，C 侧一次性编码 UTF-8，一句响应降到 0–16ms。
- `connect` / `recv_some` / `send_all` / `send_file_all` / `sleep_ms` / `tick_ms` / `append_text` / `debug`。

## 4. `std/httpdbin`：中间件与可运维

- `middleware({cors, origin, limit_rps, logfile, stopfile, server})` 声明一次，应用只写路由。
- 日志：`note()` 打屏 + 追加落盘（行首是 `now()` 的可读时间）。
- 限流：每秒窗口计数，超限 429 + `Retry-After: 1`，并立刻释放槽位。
- CORS：五个头补到所有响应；`OPTIONS` 预检不进路由，直接 204。
- 错误兜底两级：分发内 try → 500 JSON；主循环对槽位再包一层 try → 记 `errors` 并关槽位，进程不倒。
- 优雅停机：主循环每 200ms 看 `stopfile`，当前响应写完才退。
- `stats()`：`served/errors/active/slots/closed/rejected/uptime_ms/rps`，响应头带 `X-Request-No`。

## 5. 进程守护

`apps/impor_supervise/supervisor.impor`：FFI 读不回内存，拿不到 `CreateProcessW` 的 pid/句柄，因此改成 `thread_spawn` 里阻塞跑 `system("python -u Impor.py run <app>")`，用 `thread_alive` 判死活；`GET /healthz` 探活，连续 6 次失败判卡死；重启退避 1s 起翻倍到 15s，20 次封顶；硬杀只匹配自己的 `server.impor` 命令行。

## 6. 前端：`std/browser` 怎么把 DOM 读回来

宿主协议不变（一行 = 一段 `ExecuteScriptAsync`，返回值丢弃）。解法是往页面注入一个 IIFE 代理 `window.__imp`：

- `evalQ(id, code)` 用 `(0,eval)(code)` 求值后 `postMessage({k:'ret',id,v})`；
- Impor 侧发请求带自增 id，轮询管道直到收到同 id 的 `ret`，其它消息进缓冲队列；
- `watch(sel, ms)` 在页内 `setInterval` 盯文本变化，变了推 `{k:'ev',sel,ev:'change',v}`；
- `tick()` 是 Impor 侧事件循环，`dispatch(routes)` 按 sel 找处理函数。

破坏性：**无**。均为新增，旧 API 签名不变。
