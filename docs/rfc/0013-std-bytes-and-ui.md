# RFC 0013：新增 `std.bytes` 与 `std.ui`（纯 .impor，零编译器改动）

- 状态：已实现（v5.11.0）
- 影响面：新增两个标准库模块；不改词法、不改语法、不改运行时、不改任何绑定
- 对自举的意义：两个模块全部由 .impor 写成，编译器自举后可直接使用，无需再移植

## 1. 背景

v5.10.0 打通了 socket 与 WebView2，但有两件事卡住：

1. **二进制发不出去**。Impor 字符串装不下 NUL，绑定层是 `cstr`（strlen 截断 + UTF-8 重编码），
   任意字节流在第一个 NUL 处就断。
2. **DOM 无处驱动**。`impor wasm` 没有导入节（`impor/wasm.py` 里连 import section 都不生成），
   所以没法从 WASM 调 `document.*`。

两件事的最直觉解法都是「改编译器/改绑定」，但当前正处于自举阶段，任何一处 Python/C/JS 改动
都会在自举时变成一笔要重新偿还的技术债。本 RFC 选择**不改任何非 .impor 代码**，用两个纯 Impor
模块把它们各自推进到「够用」的位置。

## 2. 方案

### 2.1 `std.bytes`：用「字节串」表示字节

- 表示法：由码点 0..255 的字符组成的字符串。每个字符就是一个字节，`len()` 就是字节数。
  切片、拼接、比较直接复用字符串能力。
- 提供：`utf8_encode/utf8_decode`（真正的 UTF-8 编解码，非按码点截断）、`from_text/to_text`、
  `to_hex/from_hex`、`to_base64/from_base64`、`data_uri`、`len_of/get/slice/concat/reverse`、
  `has_nul/is_text_safe`、`head_hex`。
- 复用：hex/base64 直接调用 `std.encoding`（该模块本身是纯 Impor 的逐字符实现）。
- 能力边界（写入文档，不许含糊）：
  - 不能直接把字节交给 `std.socket` 的 `send`（会被 `cstr` 截断）。真二进制上线仍需绑定层支持 bytes 类型。
  - 不能 `fileread` 一个 PNG 再当字节用（`fileread` 走文本路径）。
  - 现阶段可用的两条路：**小文件内联**（`data_uri` 塞进 HTML/JSON）、**大文件交给 nginx 静态目录**。

### 2.2 `std.ui`：DOM 通过既有命名管道驱动

- 通道：`bindings/webview2` 宿主的管道收到的每一行都直接 `ExecuteScriptAsync`，
  因此「下发 DOM 操作」= 用 Impor 拼一条合法 JS 写进管道。页面侧不需要任何 Impor 专用 JS。
- 提供：`connect/valid/close`、`text/html/attr/add_class/remove_class/css/remove/append_text`、
  `eval_js`、`on/poll_event`。
- 事件：`on(sel, event)` 装 `addEventListener`，回调里 `chrome.webview.postMessage({k:'ev',sel,ev})`，
  宿主转写成一行 JSON 回到管道；`poll_event` 认「对象」和「被再包一层引号的 JSON 字符串」两种形态。
- 能力边界：只写不读（`ExecuteScriptAsync` 不返回结果）；要取值让页面把结果 postMessage 回来。

## 3. 与 WASM 的关系

本 RFC 不做 WASM DOM 绑定。`docs/wasm-dom-plan.md` 写明它缺什么（导入节 + JS 胶水 + 内存视图），
以及为什么留到自举完成后再动。`std.ui` 的 API 形状（`text/html/attr/on/poll_event`）刻意与将来
WASM 版保持一致，届时换实现不换调用。

## 4. 验收

- `tests/probes/bytes_selftest.impor`：29/29（含 RFC 4648 base64 向量、UTF-8 已知向量、非法序列容错）
- `apps/impor_ui/demo.impor`：真开 WebView2 窗口，4 条写 DOM 命令 + 1 次 click 事件回传，截图留证
- `verify_claims.py`：22/22（`api_frozen` 通过；本 RFC 登记的属新增，不构成破坏性变更）
