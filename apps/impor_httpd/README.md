# apps/impor_httpd —— 用 Impor 写一个真 HTTP 服务（v5.10.0）

这是「Impor 能不能做后端」的回答：能，从 `listen` 到路由到静态文件，全在这里跑起来。

分工只有一句话：

- **C 层（`bindings/socket`）** 负责 `listen / accept / recv / send / close`；
- **`impor/std/socket.impor`** 只是绑定的包装 + DLL 自动发现；
- **`impor/std/httpd.impor`（约 700 行，纯 Impor）** 负责 HTTP/1.x 解析、路由、响应构造、keep-alive。

所以协议层没有任何 C 代码，改一行 `.impor` 就生效。

## 跑起来

```bat
cd /d "C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
python Impor.py run apps\impor_httpd\server.impor 8080
```

然后浏览器打开 <http://127.0.0.1:8080/> 。端口可以省略（默认 8080），也可以传 `0` 让系统分配，
启动日志里会打印真实端口。

## 文件

| 文件 | 作用 |
| --- | --- |
| `server.impor` | 示例服务：路由参数、query、form、JSON、静态文件、错误处理各一条 |
| `public/index.html`、`public/style.css` | 静态文件（`/static/...` 走它们，带 MIME） |
| `.impor/ffi_allow.json` | ffi 白名单（允许加载 `impor_bind_socket.dll`） |
| `verify.impor` | 28 项端到端验收（自起服务、跑完关掉，纯 .impor 实现） |
| `features.impor` | 新特性被测服务：中间件 / Cookie / 内存会话 / 表单批量 / chunked 双向 / 鉴权 / 薄表 |
| `features_selftest.impor` | 16 项新特性端到端验收（自起服务、跑完关掉） |

## 支持的写法

`req` 是个字典，取值用 `req["字段"]`：

```impor
import std.httpd as web

def handler(req) {
    # req 里的字段：
    #   method / path / raw_path      GET、解码后的路径、原始路径
    #   query / raw_query             解析成字典 / 原始 query 串
    #   headers / body / form         头（字典）/ 请求体 / 表单（中文与 + 还原空格）
    #   version / peer / params       "HTTP/1.1" / "ip:port" / :id 段参数（字典）
    return web.json_resp(200, {"ok": true})
}

var r = web.router()
web.route(r, "GET", "/", index)                    # 精确匹配
web.route(r, "GET", "/users/:id", show_user)       # 路径参数 -> req["params"]["id"]
web.route(r, "POST", "/echo", echo)                # 按方法分
web.mount(r, "/static/", "apps/impor_httpd/public")  # 静态挂载（防 ../ 穿越）
web.set_verbose(true)                              # 每条请求打一行日志
web.serve("127.0.0.1", 8080, 4, r)                 # 地址 / 端口 / worker 数 / 路由器
```

响应构造函数：`web.text` / `web.html` / `web.json_resp` / `web.redirect` / `web.notfound` /
`web.bad_request` / `web.chunked`（分块传输响应，不写 Content-Length）；要加自定义头用
`web.header(resp, "名字", "值")`。
处理器抛异常会被兜成 500，不会把 worker 打死。运行期信息：`web.served()`（已服务请求数）、
`web.stop()`（让 `serve` 收手，便于测试）。

补充能力（纯 `.impor`）：

```impor
# 中间件：def mw(req, next) { ...; return next(req) }，按注册顺序包裹处理器
web.add_middleware(r, mw)

# Cookie：req["cookies"] 字典；web.cookie_get(req, "名字", "缺省")；响应上 web.set_cookie(resp, k, v, opts)
#   opts 可含 path / max_age / http_only / same_site / secure，多条 Set-Cookie 各自成行

# 内存会话：web.begin_session(req, resp) 建会话并种 Cookie；web.session_set(req, k, v)；
#   web.session(req) 取数据；web.session_drop(req) 销毁；web.session_ttl(秒) 改存活期（默认 3600）。
#   单进程内存态，带 TTL 过期，重启即失效（尚未做磁盘持久化）。

# 表单批量取值：web.form_get(req, "name", "")；web.values(req, ["name", "age"]) → 字典（先 form 后 query）

# 鉴权 / 日志中间件工厂：
#   web.add_middleware(r, web.require_key("user"))  # 会话无该字段回 401 JSON，否则放行
#   web.add_middleware(r, web.logger())             # 走完下一跳打印 方法 / 路径 / 状态码

# 薄表存储 std.store（JSON 文件-backed，非并发安全）：
#   var db = store.open(path)；store.insert(db, {...})；store.update(db, id, patch)；
#   store.get(db, id)；store.all(db)；store.find(db, 字段, 值)；store.delete(db, id)；store.save(db)
```

## 明确不支持（不要踩空）

- 只跑明文 HTTP/1.0、HTTP/1.1；**没有 TLS**，要 HTTPS 请在前面挂 nginx 反代。
- 请求与响应都支持 `Transfer-Encoding: chunked`：响应走 `web.chunked`；请求体 chunked 由服务端逐块解析后聚合成 `body`。`multipart/form-data` 尚未解析。
- 不支持 HTTP 管道化：检测到同一连接里还有多余字节时，按单请求处理然后关闭连接。
- 响应按 UTF-8 文本发，二进制（图片/zip）发不出去（绑定层字符串装不下 NUL）。
- 不发 `Date` 头：`now()` 给的是 `time.ctime()` 格式，不是 RFC1123，宁可不发也不发垃圾头。

## 验收

```bat
python Impor.py run apps\impor_httpd\verify.impor
```

28 项全部通过（当前实测 28/28），逐条覆盖：中文不乱码、`Content-Length` 按字节、
query UTF-8 解码、`/users/:id` 路径参数、POST 体原样、form（中文 + `+` 还原空格）、
HEAD 无 body 但有长度、404、405 + `Allow`、静态 HTML/CSS 与 MIME、`/static/../server.impor` 403、
处理器异常兜 500、302 + `Location`、keep-alive 单连接连发 3 个请求、8 并发全 200、`/health` 计数递增。

```bat
python Impor.py run apps\impor_httpd\features_selftest.impor
```

新特性 16/16：中间件放行 + 补响应头、登录种 `Set-Cookie`、内存会话跨请求保留、`values` 批量读 form、
chunked 响应带 `Transfer-Encoding` 且不写 `Content-Length`、分块帧内主体正确、未登录回 401、
登录后放行受保护路由、chunked 请求体多块重组（含中文）、薄表插入 / 列表可见 / 标记完成。

## 一个真踩过的坑（留着提醒后来的人）

`_handle_conn` 里曾经把循环变量叫 `round`，**遮住了内建 `round()`**，于是
`round((clock()-t0)*1000)` 变成「调用整数」，worker 线程抛
`CallError: 不是可调用对象 [E1099]`，表现是响应发出去后连接被重置。
改名 `turns` 就好了。别用 `round` / `text` / `header` 这类内建名当变量。
