# RFC 0014 — 二进制通道、TLS 边界与 WASM DOM 绑定

- 状态：已实现（v5.12.0）
- 影响面：新增 `std.mem`、`std.netbin` 两个模块（+17 个公开函数）、新增 `.impor/ffi_allow.json` 白名单项、新增两个示例应用；**未改动任何关键字/内建/错误码**

## 1. 动机

v5.11.0 交付的 `std.bytes` 只解决了“字节在语言里怎么表示”，`std.ui` 只解决了“JS 怎么下发”。
用户随后否决了这个降级结论：**图片/二进制必须真发得出去，WASM 必须真能碰 DOM。**

## 2. 二进制：为什么必须在 std 层新开一个模块

- `std/socket.send` 走 `cstr`：遇到 `0x00` 截断，PNG 必然坏。
- 修 `bindings/socket` 的 C 代码可以解决，但那要动 C 源；本版坚持“源码只用 `.impor`”，因此走 FFI。
- winsock 的 `send(fd, void*, len, 0)` 只吃整数参数 → 只要能把字节写进内存、把地址当整数传下去，就能发任意二进制。

## 3. 新增 API

### std.mem（9 个导出）

`alloc` / `put8` / `put_bytes` / `put32` / `put_text` / `zero` / `save_buf` / `save_ints`（另 `_wpath` 内部）

### std.netbin（10 个导出）

`startup` / `cleanup` / `listen` / `accept` / `send_buf` / `send_text` / `file_size` / `send_file` / `recv_to_file` / `close_sock`

破坏性：**无**。均为新增，旧 API 签名不变。

## 4. 白名单变更

`.impor/ffi_allow.json` 增加：`msvcrt.dll`、`ws2_32.dll`、`kernel32.dll`、`user32.dll`、`gdi32.dll`、`shell32.dll`、`advapi32.dll`、`ucrtbase.dll`、`ntdll.dll`。
原因：模块内裸库名会按脚本目录做存在性检查，只有绝对路径 + 根白名单登记的组合能同时通过两道校验。

## 5. TLS 边界

Impor 不实现 TLS。`docs/部署-nginx-TLS.md` 给出 nginx 反代方案并附实测记录（自签证书、8443、PNG 与 0x00..0xFF 经 TLS 后 sha 一致）。
理由：纯 Impor 手写 TLS 握手成本远大于多一个进程的收益；边界定为 **Impor = 业务与字节，nginx = 传输安全**。

## 6. WASM DOM

- 自写字节序列生成带 import 节的 `.wasm`（`apps/impor_wasm_dom/emit.impor`），导入 `env.dom_text(i32,i32)`；
- 内存契约：UTF-8 文本置于偏移 0，长度按字节数；
- 宿主胶水由 `.impor` 生成并内联进页面；
- 验收：Node 校验结构 + Node 实跑 import + WebView2 截图确认 DOM 被改写。

不改变 `impor wasm` 命令行为（本版仍是“应用自己生成模块”）；迁进编译器列为后续项。

## 7. 兼容性与回滚

- 新增模块未登记进 `std/__pkg__`，`use std` 行为不变；需显式 `import std.mem` / `import std.netbin`。
- 回滚方式：删除两模块与两个 app，白名单保留无害（多了几行允许项）。
