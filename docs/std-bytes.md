# `std.bytes`：在纯 Impor 里做字节

## 一句话

`std.bytes` 里「字节串」= 由码点 0..255 的字符组成的字符串。一个字符就是一个字节，
`len()` 就是字节数。这是**在不动运行时、不动绑定**的前提下，Impor 能拿到的、最接近二进制的表示。

## 为什么不是真 bytes 类型

要加真 bytes 类型，得同时改三处：词法/语法（新类型字面量）、运行时（不可变字节容器）、
绑定层（`send` / `fileread` / `filewrite` 走字节通道而不是 `cstr`）。当前正在自举，
这三处都属于「以后要拿 .impor 重写一遍」的资产，先不碰。

所以现阶段的分工是：

| 需求 | 现在怎么做 | 需要真 bytes 吗 |
| --- | --- | --- |
| 把中文/Emoji 编成 UTF-8 | `std.bytes.from_text` | 不需要 |
| 算字节数（不是字符数） | `len_of` | 不需要 |
| 图片给小页面显示 | `data_uri` 内联进 HTML | 不需要 |
| 小文件塞进 JSON 传 API | `to_base64` / `to_hex` | 不需要 |
| 大文件下载 | nginx 静态目录拜访（`docs/部署-nginx-TLS.md`） | 不需要 |
| 流式上传/下载真二进制 | **做不了**（`cstr` 在第一个 NUL 截断） | 需要 |
| 直接读 PNG 成字节 | **做不了**（`fileread` 走文本路径） | 需要 |

## API

```impor
import std.bytes as by
```

构造与基本操作：

| 函数 | 说明 |
| --- | --- |
| `from_ints(nums)` | 整数数组 → 字节串（取低 8 位） |
| `to_ints(b)` | 字节串 → 整数数组（调试/落盘用） |
| `len_of(b)` | 字节数 |
| `get(b, i)` | 第 i 个字节，越界返回 `-1`（方便写扫描循环） |
| `slice(b, start, end)` | 切片，自动夹边界 |
| `concat(a, b)` / `reverse(b)` | 拼接 / 反转字节序 |

编码：

| 函数 | 说明 |
| --- | --- |
| `utf8_encode(s)` / `from_text(s)` | 文本 → UTF-8 字节（标准 1/2/3/4 字节规则） |
| `utf8_decode(b)` / `to_text(b)` | UTF-8 字节 → 文本；非法序列替换成 U+FFFD，不抛异常 |
| `to_hex(b)` / `from_hex(h)` | 十六进制（复用 `std.encoding`） |
| `to_base64(b)` / `from_base64(s)` | base64（复用 `std.encoding`） |
| `data_uri(ctype, b)` | `data:<ctype>;base64,<...>`，直接塞 `<img src=...>` |
| `head_hex(b, n)` | 前 n 字节的 hex，日志用 |

检查：

| 函数 | 说明 |
| --- | --- |
| `has_nul(b)` | 是否含 NUL（含 NUL 的内容不能进 `cstr` 通道、也不能进裸 JSON 字符串） |
| `is_text_safe(b)` | 无 NUL 且 UTF-8 合法（解码后重新编码逐字节一致） |

## 已验证的向量（`tests/probes/bytes_selftest.impor`，29/29）

```
"中"        -> e4b8ad
"你好"      -> e4bda0e5a5bd
"😀"        -> f09f9880
base64: "Man" -> TWFu / "Ma" -> TWE= / "M" -> TQ==
base64: "你好" -> 5L2g5aW9
非法 UTF-8 "e4"（截断）-> U+FFFD
```

`to_base64` 的字节输入是「0..255 字符」的字节串，`std.encoding` 逐字符 `ord()` 取值，
所以对 128..255 的字节也是对的 —— 这是它和「直接把中文码点切 8 位」的关键区别。

## 典型用法

**1）把图片内联进 HTML（不需要任何二进制通道）**

```impor
var png = by.from_hex("89504e470d0a1a0a...")     // 小图标，几十字节可行
var html = "<img src='" + by.data_uri("image/png", png) + "'>"
```

**2）给 API 返回 base64 文本，让前端自己还原**

```impor
var body = by.to_base64(by.from_text("你好"));   // "5L2g5aW9"
```

**3）算真实字节长度（Content-Length 必须用字节，不是字符）**

```impor
var n = by.len_of(by.from_text(text));           // "你好" -> 6，不是 2
```

**4）进入 `cstr` 前的安全门**

```impor
if by.is_text_safe(b) == false {
    // 该内容不能直接塞进 header/JSON 裸字符串，改用 base64
}
```

## 坑

- `chr(0)` 能造出 NUL 字节，但**别把含 NUL 的内容交给绑定**：`cstr` 会在那里截断，且 JSON 裸字符串也不合法。
- `fileread` 读出来的文本再 `utf8_encode` 只会得到「文本的 UTF-8」，不是文件原始字节。
- `data_uri` 只适合**小**内容（base64 会膨胀约 33%）；超过几十 KB 请走 nginx 静态目录。
