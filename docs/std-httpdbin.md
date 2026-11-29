# `std/httpdbin`：一套栈同时扛「二进制 + keep-alive + 并发」

v5.13.0 起，Impor 的后端有两条线：

| | 传输层 | 二进制 | keep-alive | 并发 | 中间件 |
|---|---|---|---|---|---|
| `std/httpd`（5.10.0） | `bindings/socket`（cstr send） | ✗ | ✓ | ✓ | ✗ |
| `std/httpdbin`（5.13.0） | `std.netbin`（winsock 裸 send） | ✓ | ✓ | ✓ | ✓ |

`std/httpdbin` 的定位是「同一套栈」：路由、响应构造、静态挂载、query/body 解析全部复用 `std/httpd` 的公开 API，
只把传输层换掉。所以从 `std/httpd` 迁过来不用改写业务代码。

## 1. 最小可跑的服务

```impor
import std.httpdbin as hd
import std.json as json

var CFG = {"port": 18101, "max_conns": 12, "cap": 16384, "idle_ms": 6000, "sleep_ms": 1,
           "cors": true, "origin": "*", "limit_rps": 200,
           "logfile": "apps/impor_httpbin/_live/access.log",
           "stopfile": "apps/impor_httpbin/_live/stop.flag"}

hd.middleware(CFG)
var r = hd.router()
r.route("GET", "/healthz", health)
r.route("GET", "/shot.png", shot)
r.route("POST", "/echo", echo)
r.route("GET", "/admin/stats", stats)
r.route("POST", "/admin/stop", stop_now)
r.mount("/static", "apps/impor_httpbin/public")
r.notfound(not_found)

hd.serve(r, CFG["port"])
```

`serve` 返回时打印「共处理 N 个请求，错误 M 次」，可以直接写进日志。

跑：

```powershell
cd "C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
python Impor.py run apps\impor_httpbin\server.impor
```

配置在 `apps/impor_httpbin/config.json`（外置，改完不用改代码）：`port` / `max_conns` / `cap` /
`idle_ms` / `sleep_ms` / `cors` / `origin` / `limit_rps` / `logfile` / `stopfile` / `static_root` / `verbose`。

## 2. 中间件都在做什么

- **日志**：`note(s)` 打屏并追加到 `logfile`，行首带可读时间。访问日志一行一个请求（含状态码、耗时、`X-Request-No`）。
- **限流**：按秒分桶（`nb.tick_ms()/1000` 当窗口号）。超限直接 `429` + `Retry-After: 1`，并立刻关掉槽位不占资源。
  实测 `limit_rps: 3` 连打 7 次：`200,200,200,429,429,429,429`，过一秒恢复 200。
- **CORS**：`Access-Control-Allow-Origin / Methods / Headers / Max-Age / Vary` 补到**所有**响应；
  `OPTIONS` 预检不进路由，直接 `204`。
- **错误兜底两级**：① `_dispatch` 里 try，异常 → `500` JSON（README 的 `/debug/boom` 就是专门用来打这一层）；
  ② `serve` 主循环对每个槽位再包一层 try，异常记 `errors` + 关槽位，**进程不倒**。
- **优雅停机**：主循环每 200ms 检查 `stopfile` 是否存在，`POST /admin/stop` 或直接建这个文件都会走同一条路；
  当前响应写完才退出，不会截断在途响应。

`stats()` 返回 `served / errors / active / slots / closed / rejected / uptime_ms / rps`；`/admin/stats` 就是把它当 JSON 输出。

## 3. 底层为什么这么绕（踩过的坑，别重复试）

1. **非阻塞**：`ioctlsocket(FIONBIO)` 本机恒返回 -1；手工拼 64 位 `fd_set` 的 `select` 恒报「有数据」；
   `WSAPoll` 恒返回 `4294967295`（err=0）。可用方案只有 `WSAEventSelect`：
   `CreateEventW` 建事件 → `WSAEventSelect(fd, h, 1|8|32)` → `WaitForSingleObject(h, 0)`（258 = 未就绪，0 = 就绪），
   而且 winsock 会顺手把 socket 切成非阻塞。
2. **FFI 的 int 是无符号**：失败返回 `-1` 会变成 `4294967295`，于是 `n < 0` 永假、`n > 0` 永真。
   所有可能失败的返回值都必须过 `netbin.sgn()`。
3. **`TCP_NODELAY` 必须开**：不开时 keep-alive 上单次 `send` 会被拖到 ~330ms（Nagle 攒包）。`arm()` 里已经设了。
4. **别用 `mem.put_text` 拼响应**：它逐字节 `memset`，每次 FFI ≈1ms，150 字符的响应头要 141ms。
   用 `send_text_fast` / `send(fd, cstr, len)`，让 C 侧一次编码 UTF-8，一句响应 0–16ms。
5. **`fileread` 会吃掉 `\r`**（Python 文本模式的 universal newline）：请求一律先 `_tonl` 去掉 `\r`，
   之后按 `\n` 切，`\n\n` 当头部结束哨兵；真正发出去的响应仍是 `\r\n`。
6. **cwd 不一致是隐形地雷**：5.13.0 已把 `impor/cli.py` 的原生产物工作目录改成进程 cwd，和解释器模式一致。

## 4. 验收数字（可复现）

```powershell
python Impor.py run apps\impor_httpbin\selftest.impor
```

`apps/impor_httpbin/selftest.impor` 是纯 `.impor` 的端到端自测（自己用 `netbin.connect` 当客户端），
覆盖：连接、`/healthz` 200 且 `"ok":true`、CORS 头、keep-alive 第 2/3 个请求、`HEAD /shot.png` 的
`Content-Length: 20798`、`HEAD /bytes` 的 `Content-Length: 256`、GET PNG 实收 ≥ 20798 字节、
未知路径 404、`/debug/boom` → 500、500 之后 `/healthz` 仍 200、8 条并发全 200 —— **14/14 PASS**。

两个自测自身的坑：HEAD 响应不能等 body；中文响应体要按 `nb.u8len(s)` 和 `Content-Length` 比，否则永远等不齐（表现为 500）。
