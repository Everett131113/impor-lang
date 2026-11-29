# apps/impor_httpbin — 一套栈跑「二进制 + keep-alive + 并发 + 中间件」（v5.13.0）

`std/httpdbin` 的参考应用。传输层是 `std.netbin`（winsock 裸 `send`），所以图片/二进制不会被 NUL 截断；
路由与响应构造复用 `std/httpd` 的公开 API。

## 跑

```powershell
cd "C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
python Impor.py run apps\impor_httpbin\server.impor     # 端口 18101
```

浏览器/curl 打开：

| 路径 | 说明 |
| --- | --- |
| `/healthz` | `{"ok":true, "served":…}`，守护也靠它 |
| `/shot.png` | 20,798 B PNG（sha 与 `public/shot.png` 一致） |
| `/bytes` | 256 字节 `0x00..0xFF` |
| `/echo`（POST） | 回显 body/query，验证 form 与 JSON |
| `/static/…` | 挂载 `public/` |
| `/admin/stats` | `served/errors/active/slots/closed/rejected/uptime_ms/rps` |
| `/admin/stop`（POST） | 优雅停机（等价于建 `stopfile`） |
| `/debug/boom` | 故意抛异常，用来验证 500 兜底与「进程不倒」 |

## 自测（纯 .impor 客户端）

```powershell
python Impor.py run apps\impor_httpbin\selftest.impor      # 需要 server 已在跑
```

覆盖 14 项：健康检查、CORS 头、keep-alive 连发、HEAD 的 `Content-Length`、PNG 实收字节数、404、500、
500 之后仍存活、8 条并发 —— 实测 **14/14 PASS**。

## 配置

`config.json`（外置，改完不用动代码）：`port` / `max_conns` / `cap` / `idle_ms` / `sleep_ms` /
`cors` / `origin` / `limit_rps` / `logfile` / `stopfile` / `static_root` / `verbose`。
`limit_rps` 是每秒请求上限，超限返回 `429` + `Retry-After: 1`。

细节与踩坑见 [`docs/std-httpdbin.md`](../../docs/std-httpdbin.md)。
