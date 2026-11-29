# WASM 导出 + 最小 DOM 绑定：现状与待办（v5.11.0）

## 结论先写

**本轮不做 WASM DOM 绑定**，原因不是「不想」，而是它必须动非 .impor 代码：

1. `impor/wasm.py` **没有 import section 支持**（当前导出的模块只有函数/内存/表，
   没有 `(import "env" "dom_set_text" ...)` 这类声明）——没有导入节，WASM 里就不可能调到 JS 侧的任何函数。
2. 即使补了导入节，还要有**配套 JS 胶水**（在 `instantiate` 时提供 `env` 对象、把字符串跨边界传递），
   这份胶水天然是 .js。
3. 字符串跨边界需要**内存视图约定**（谁分配、谁释放、长度在哪、编码是 UTF-8 还是 UTF-16）。

这三件都在 Python/JS 里。当前自举未完成，按你的要求「只用 .impor」，这条线只写方案、不落代码。

## 已经落地的替代实现：`std.ui`

DOM 操作现在走 WebView2 命名管道（见 `docs/rfc/0013-std-bytes-and-ui.md` 与 `apps/impor_ui/README.md`）：

- Impor 拼 JS 文本 → 写进管道 → 宿主逐行 `ExecuteScriptAsync`
- 页面事件 `chrome.webview.postMessage` → 宿主转写成一行 JSON → 回到管道 → `ui.poll_event`
- 页面侧零 Impor 专用 JS，全部逻辑由 .impor 驱动

`std.ui` 的 API 形状（`text/html/attr/add_class/css/on/poll_event`）刻意与将来 WASM 版一致，
将来换实现不换调用方代码。

## WASM DOM 落地时要做的事（照此执行即可，不必重新设计）

### 第一步：给 `impor/wasm.py` 加导入节

- 在模块段允许声明一组 `import`（module="env"，name=函数名，type=函数签名）。
- 导出侧保持现状（`export` 的函数进 export section）。
- 需要一个 .impor 侧能表达「这些名字来自宿主」的语法位置 —— **这是唯一需要语法决策的点**，
  可选：`#wasm_import("env","dom_text") def dom_text(...)` 注解式，或独立的 `wasm_import` 语句。
  （注：语法糖自 v3.5 冻结，真要加也是加一条显式声明语句，不加隐式糖。）

### 第二步：定内存契约（先定死，别边写边改）

- 字符串统一 **UTF-8 + 长度参数**，不用 UTF-16。
- 由 Impor 侧分配缓冲（`malloc` 风格导出），JS 侧只读；返回值同理，由 Impor 侧回收。
- 约定三个导出：`__alloc(n) -> ptr`、`__free(ptr)`、`__len_of_last()`。
- 所有 DOM 函数签名统一：`(ptr, len) -> i32`（0 成功、非 0 为错误码）。

### 第三步：JS 胶水（约 80 行）

```js
const env = {
  dom_text: (ptr, len) => { document.querySelector(decode(ptr,len)) ... },
  // ...
};
```

胶水只做三件事：`TextDecoder` 解码、调用 DOM、把异常折成错误码。**不含任何业务逻辑**。

### 第四步：验收口径（照 v5.10/v5.11 的惯例）

- `apps/impor_wasm_dom/`：一个页面 + 一个 `.impor`，点按钮改标题、读输入框值。
- 并用 `std.ui` 的同一份 `.impor` 在 WebView2 下跑一遍，两边行为一致才算通。
- 浏览器真机跑（Chrome + Firefox 各一次），不只是 node。

## 为什么值得等

自举完成后，`impor/wasm.py` 本身也要换成 .impor 实现。现在就大改它，等于给自举加一笔
要重新偿还的债；而 `std.ui` 已经把「Impor 能驱动 DOM」这件事证明并交付了，
用户价值先落地，WASM 那条线等自举后一次性做对。
