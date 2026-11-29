# WASM 导出 + 最小 DOM 绑定（v5.12.0 已落地）

这份文档取代 `docs/wasm-dom-plan.md` 里“等自举后再做”的结论：**不等了，已经实现。**

## 老问题

`impor wasm` 的生成器（`impor/wasm.py`）只写导出节，**不写 import 节**。后果是：

- WASM 拿不到任何外部函数 → 碰不到 DOM、碰不到 console、碰不到宿主的任何东西；
- 想 `instantiateStreaming` 也没法声明依赖。

## 新做法：自己拼字节

`apps/impor_wasm_dom/emit.impor` 按 WASM 二进制规范逐节拼：

```text
魔数 + 版本
type(1)     (i32,i32)->() 与 ()->i32
import(2)   env.dom_text  kind=func type=0
function(3) 本地 0 号函数 -> type 1
memory(5)   1 页（64KB）
export(7)   memory / run
code(10)    run(){ dom_text(0,len); return 1 }
data(11)    文本落在内存偏移 0
```

拼出来的模块 139 字节，`std.mem.save_ints` 直接落盘成 `dom.wasm`。

> 这同时补上了 `impor wasm` 的最大缺口：**import 节现在有真实样本可参照**，后续把它搬进编译器只是“把同样的字节序列写进 `wasm.py`”，不再需要猜。

## 内存契约

- 一块线性内存，初始 1 页；
- 字符串按 UTF-8 放在偏移 0，长度是字节数（不是字符数）；
- import 签名固定 `(ptr: i32, len: i32) -> ()`，宿主按 `ptr/len` 切片解码。

## 宿主 JS 胶水（由 .impor 生成，不是手写文件）

```js
const B64 = '<base64 of dom.wasm>';
const wasmBytes = Uint8Array.from(atob(B64), c => c.charCodeAt(0));
const env = { dom_text: (ptr, len) => {
  const mem = new Uint8Array(inst.exports.memory.buffer, ptr, len);
  document.getElementById('out').textContent = new TextDecoder().decode(mem);
} };
inst = new WebAssembly.Instance(new WebAssembly.Module(wasmBytes), { env: env });
inst.exports.run();
```

把 base64 内联进页面，是为了绕开 `file://` 下外部脚本/`fetch` 的各种限制；页面走 HTTP 服务时也可以改成 `instantiateStreaming`。

## 验收（三重）

| 验收 | 手段 | 结果 |
| --- | --- | --- |
| 结构合法 | Node `WebAssembly.Module` | exports = memory + run，imports = env.dom_text |
| 真执行 | Node 实例化并替换 dom_text | `run()` 返回 1，拿到 `这一行是 WASM 模块通过 import 写进 DOM 的`，内存首字节 0xe8 |
| 真改 DOM | WebView2 打开页面截图 | 页面文本被 WASM 写入，状态行显示返回值与内存首字节 |

截图：`apps/impor_wasm_dom/_shot.png`。

## 边界

- 单 import、单函数、单内存块，属于**最小可用**绑定，不是通用 WASM 后端。
- 文本 ≤ 63 字节（`i32.const` 单字节编码）；再长需要多字节 sleb128。
- 不是 `impor wasm` 命令的输出 —— 它是 `.impor` 应用自己生成的模块。把这段逻辑迁进编译器是下一步，不是本版承诺。
