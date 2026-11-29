# apps/impor_wasm_dom — WASM 导出 + 最小 DOM 绑定（v5.12.0）

之前的 `impor wasm` 只生成导出、**不生成 import 节**，所以 WASM 出不去也进不来，碰不到 DOM。
这一版不再依赖那个后端：**由 `.impor` 代码自己按 WASM 二进制格式拼字节，写出一个带 import 的 `.wasm`。**

## 三件套

| 文件 | 由谁生成 | 说明 |
| --- | --- | --- |
| `dom.wasm` | `emit.impor` | 139 字节，导出 `memory` 与 `run`，唯一 import 是 `env.dom_text(i32 ptr, i32 len)` |
| `glue.js` | `emit.impor` | JS 胶水：实现 `env.dom_text`，把 WASM 内存里的字节解码后写进 `<div id="out">` |
| `index.html` | `emit.impor` | 页面，把胶水内联进去（避免 file:// 下外部脚本被挡） |

## 一条命令重生成

```powershell
cd "C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
python Impor.py run apps\impor_wasm_dom\emit.impor
```

输出：

```text
待写进内存的文本：52 字节
.wasm 写入 139 字节（模块共 139 字节，文本 52 字节）
done: apps/impor_wasm_dom/dom.wasm / glue.js / index.html（base64 长度 188）
```

## 生成的模块长什么样

节顺序与内容（十六进制含义）：

| 节 | id | 内容 |
| --- | --- | --- |
| type | 1 | 两个签名：`(i32,i32)->()`、`()->i32` |
| import | 2 | `env.dom_text`，kind=func，type=0 |
| function | 3 | 本地函数 0 → type 1 |
| memory | 5 | 1 页 64KB |
| export | 7 | `memory`(mem 0)、`run`(func 1) |
| code | 10 | `run(){ dom_text(0, 52); return 1 }` |
| data | 11 | 52 字节 UTF-8 文本，落在内存偏移 0 |

## 验收（两种，都不靠猜）

**1) 结构合法** —— 用 Node 当独立裁判（只是验证工具，不参与生成）：

```text
WASM OK, exports [{"name":"memory","kind":"memory"},{"name":"run","kind":"function"}]
imports [{"module":"env","name":"dom_text","kind":"function"}]
```

**2) 真跑起来** —— 同样在 Node 里实例化，把 `env.dom_text` 换成会打印的实现：

```text
run() 返回 1
WASM 写进"DOM"的文字: 这一行是 WASM 模块通过 import 写进 DOM 的
内存第0字节: e8
```

**3) 浏览器里改 DOM** —— WebView2 宿主打开 `index.html`，页面显示：

> 这一行是 WASM 模块通过 import 写进 DOM 的
> run() 返回 1，WASM 内存第 0 字节 = 0xe8（就是那行字的第一个字母）

截图见 `_shot.png`。

## 诚实边界

- 这是**最小**绑定：一个 import、一个导出函数、一块内存。够证明“WASM → DOM”通路成立，不是通用 WASM 后端。
- JS 胶水是宿主侧必需的桥（WASM 规范本身不认识 DOM），但**胶水也由 `.impor` 生成**，不是手写文件。
- 文本上限 63 字节：`i32.const` 在这里按单字节编码，超过要走多字节 sleb128，暂未实现。
- 想发到真实浏览器（不是 WebView2），把 `index.html` + `dom.wasm` 用 `apps/impor_binhttp` 那种二进制服务挂出去即可（`application/wasm` 正确 MIME 时可用 `instantiateStreaming`）。
