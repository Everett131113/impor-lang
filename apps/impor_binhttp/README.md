# apps/impor_binhttp — 纯 .impor 发真二进制（v5.12.0）

这个应用回答一个问题：**Impor 到底能不能发图片/任意二进制，而不是只能发文本？**

结论：能。整个过程没有一个 `.py` / `.c` / `.js` 源文件参与，全部是 `.impor` 代码 + 系统 DLL 的 FFI。

## 它怎么做到的

| 层 | 文件 | 干的事 |
| --- | --- | --- |
| 内存 | `impor/std/mem.impor` | `VirtualAlloc` 申请内存，`memset(addr, byte, 1)` 逐字节写任意 0..255，`save_buf/save_ints` 把内存落盘 |
| 网络 | `impor/std/netbin.impor` | winsock 直接用 `send(fd, 地址, 长度, 0)`，绕开 `cstr`，任意 NUL / 高位字节都能发 |
| 应用 | `apps/impor_binhttp/server.impor` | 监听 127.0.0.1:18100，`Content-Length` 用真实字节数，图片按原始字节流发出 |

为什么原来的 `std/socket` 不行：它的 `send` 走 `cstr`，字符串遇到第一个 `0x00` 就断，PNG 里全是 0x00，所以必定截断。

## 跑起来

```powershell
cd "C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
python Impor.py run apps\impor_binhttp\server.impor
```

然后浏览器打开 <http://127.0.0.1:18100/>，会看到一张 PNG 图片被正常渲染。

## 路径与验收

- `/` ：UTF-8 HTML 页（含 `<img src='/shot.png'>`）
- `/shot.png` ：`public/shot.png` 的原始字节（20,798 B）
- `/bytes.bin` ：`0x00` 到 `0xFF` 共 256 字节（专门验证 NUL 不被截断）
- 其它：404

## 本机实测记录（2026-11-29）

```text
源  20798B  sha=19D4FFCAC78EB4978C2BC2B6ACB33F6144B2B6103A8DB3715B17E4DB3251195F
收  20798B  sha=19D4FFCAC78EB4978C2BC2B6ACB33F6144B2B6103A8DB3715B17E4DB3251195F
PNG 字节逐字节一致 = True

bytes.bin 长度=256  前16=00 01 02 03 04 05 06 07 08 09 0a 0b 0c 0d 0e 0f  末4=fc fd fe ff
```

浏览器侧也验过：WebView2 打开 `http://127.0.0.1:18100/` 后页面里的图片正常显示，截图见 `_shot.png`。

## 已知边界（诚实说明）

- FFI 只能把值**写进**内存，没有“把内存读成整数”的导出函数。所以要解析请求内容，只能 `recv` → `WriteFile` 落盘 → `fileread` 当文本读（HTTP 请求头是 UTF-8，够用）。
- 目前是**阻塞单线程** accept 循环，适合演示与小流量；高并发请配合 5.10.0 的 `bindings/socket`（它走 C 绑定，支持 worker 池，但发不了二进制）。
- 端口写死 18100，如需改端口改 `server.impor` 顶部的常量。

## 目录

```text
apps/impor_binhttp/
├── server.impor        服务本体
├── public/shot.png     要发的二进制素材（20,798B）
├── deploy/             交给 nginx 做 TLS 的配置与脚本
└── _shot.png           浏览器渲染取证截图（非发布必需）
```

## 需要登记 FFI 白名单

`netbin`/`mem` 用的是系统 DLL 绝对路径，需要在项目根 `.impor/ffi_allow.json` 里登记库名（见发布包内该文件）。缺一行就会报 `FFIAccessError`。
