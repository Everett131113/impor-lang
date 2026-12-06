# 一小时 Impor

> 版本：**5.14.0**（与 `VERSION` 一致）。本文所有代码块都在 5.14.0 上实机跑过，输出就是文中写的那个。
> 读完约 45 分钟，最后留 15 分钟让你自己改三个程序。

这份教程只讲一件事：**让你能读懂、能改、能写**。语法细节查 `docs/语言规范.md`，报错含义查 `docs/errors.md`，这里不抄它们。

---

## 0. 先记住三句话

1. Impor 用**缩进**分块，不用大括号。
2. 报错时它一定给你**非零退出码 + stderr**；退出码 0 就代表真的成功了。
3. 整数是 64 位（int64），溢出会明确报 `E1012`，不会悄悄变成别的数。

---

## 1. 十分钟：跑起来

三种入口，都在项目根目录下执行：

```
python Impor.py run 程序.impor      # 运行
python Impor.py repl                # 交互式，一行一行试
python Impor.py new 新文件.impor    # 生成模板
```

装过 `pip install -e .` 之后可以把 `python Impor.py` 换成 `impor`。

第一个程序：

```impor
print("你好，Impor")
var 名字 = "小明"
print("欢迎，", 名字)
print(1 + 2 * 3)
```

输出：

```text
你好，Impor
欢迎， 小明
7
```

`print` 一次可以给多个值，它们之间用空格隔开。

### 退出码是你的朋友

| 退出码 | 含义 | 你会看到什么 |
|---|---|---|
| 0 | 成功 | 只有正常输出 |
| 1 | 运行时错误 | `运行错误: 第N行 ... [E1008]` |
| 2 | 语法错误 | `语法错误: 第N行 列M ... [E2003]` |
| 3 | 用法错误 | 命令参数不对 |
| 4 | 构建失败 | 原生/IR 后端编不过 |

所以脚本里判断成败，看退出码就够了，不要去 grep 输出文字。想看完整 Python 堆栈时加环境变量 `IMPOR_DEBUG=1`。

### 两个必须知道的命令

```
python Impor.py check 程序.impor    # 语法+导入+lint+格式，任一失败返回非 0
python Impor.py fmt 程序.impor      # 自动排版
```

`check` 适合放进提交前的手动清单：它比运行时更早发现问题。

---

## 2. 十分钟：变量、值、运算

### 声明与赋值

```impor
var 年龄 = 17          // 声明并赋值
年龄 = 18              // 直接赋值（已有变量）
set 年龄 = 19          // 老写法，等价
年龄 += 1              // 复合赋值：+= -= *= /= %=
print(年龄)
```

输出：

```text
20
```

注释有两种写法，`//` 和 `#` 都是注释到行尾：

```impor
// 这是注释
# 这也是注释
print("注释不执行")
```

> 注意：`//` 是注释，所以 Impor **没有** `//` 整除运算符。要整除用 `div(a, b)`。

### 六种值

```impor
var 整数 = 42
var 小数 = 3.5
var 文本 = "你好"
var 开关 = true
var 空 = none
var 列表 = [1, 2, 3]

print(整数, 小数, 文本, 开关, 空)
print(type(整数), type(文本), type(列表))
```

输出：

```text
42 3.5 你好 True None
int str list
```

`none` / `null` / `nil` 三个写法等价，打印出来都是 `None`。布尔同理：字面量写 `true` / `false`，打印出来是 `True` / `False`。

### 运算

```impor
print(10 / 4)        // 2.5：/ 一定得小数
print(div(10, 3))    // 3：整除
print(10 % 3)        // 1：取余
print(abs(-7))       // 7
print(10 > 3 and 2 < 1)      // false
print(10 > 3 or 2 < 1)       // true
print(not false)             // true
print(10 > 3 ? "大" : "小")   // 三元：大
```

输出：

```text
2.5
3
1
7
False
True
True
大
```

数字和文本**不会**自动互转。拼接前先 `to_str`：

```impor
var 分 = 95
print("得分：" + to_str(分))
print(to_num("12") + 1)
```

输出：

```text
得分：95
13
```

不转就相加会明确报错，这是故意的：

```impor
print(1 + "a")
```

输出（stderr，退出码 1）：

```text
impor: 运行错误: 第1行 列9: TypeError: 不能将字符串与数字相加（请用 to_str() 显式转换） [E1002]
```

---

## 3. 十分钟：分支与循环

### 分支

```impor
var 分 = 85
if 分 >= 90
    print("优")
elif 分 >= 80
    print("良")
else
    print("继续努力")
```

输出：

```text
良
```

缩进就是块，没有 `end`，也没有花括号。

### 循环

```impor
var 和 = 0
for i in range(1, 5)
    和 += i
print("1..4 求和 =", 和)

var n = 0
while n < 3
    n += 1
    print("第", n, "轮")
```

输出：

```text
1..4 求和 = 10
第 1 轮
第 2 轮
第 3 轮
```

`range(1, 5)` 是 **1 到 4**，右端不包含。要 `break` / `continue` 也照常写。

### 遍历容器

```impor
for 名 in ["甲", "乙", "丙"]
    print("名字:", 名)

var 分数 = {"语文": 90, "数学": 95}
for 科目 in 分数
    print(科目, "=", 分数[科目])
```

输出：

```text
名字: 甲
名字: 乙
名字: 丙
语文 = 90
数学 = 95
```

---

## 4. 十分钟：函数

### 定义与调用

```impor
def 加(a, b)
    return a + b

def 阶乘(n)
    if n <= 1
        return 1
    return n * 阶乘(n - 1)

print(加(1, 2))
print(阶乘(5))
```

输出：

```text
3
120
```

> **默认参数还没实现**。写 `def 加(a, b = 10)` 会得到明确的 `E2007：默认参数尚未实现`，不会偷偷按别的方式跑。所以老实写全参数，或者自己用 `if` 兜底。

### 函数是一等值

```impor
def 翻倍(x)
    return x * 2

var f = 翻倍
print(f(3))

def 套用(fn, v)
    return fn(v)

print(套用(翻倍, 10))
```

输出：

```text
6
20
```

### 闭包与匿名函数

```impor
def 造计数器()
    var n = 0
    def 加一()
        n += 1
        return n
    return 加一

var c = 造计数器()
print(c(), c(), c())

var 平方 = lambda x: x * x
print(平方(7))
```

输出：

```text
1 2 3
49
```

匿名函数写成 `lambda x: 表达式`，多个参数写 `lambda (a, b): 表达式`。它只接受一个表达式，不能写语句块。

### 泛型约束（知道有这回事就够）

```impor
def 最大<T>(a, b)
    if a > b
        return a
    return b

print(最大(1, 2))
```

输出：

```text
2
```

参数类型在声明期约束、运行期擦除。同一调用里把 `T` 绑成两种类型会被拦下（`impor check` 报 `generic-mismatch`）。

---

## 5. 五分钟：容器与文本

### 列表

```impor
var a = [3, 1, 2]
arrappend(a, 4)
print(a, len(a))
print(a[0], a[-1])
print(a[1:3])
a[0] = 9
print(a)
```

输出：

```text
[3, 1, 2, 4] 4
3 4
[1, 2]
[9, 1, 2, 4]
```

下标从 0 开始，`-1` 是最后一个，`a[起:止]` 是切片（右端不含）。

### 字典

```impor
var d = {"名": "小明", "分": 92}
print(d["名"], d["分"], len(d))
d["分"] = 95
print(d)
```

输出：

```text
小明 92 2
{'名': '小明', '分': 95}
```

### 文本

```impor
var s = "Hello"
print(len(s), upper(s), lower(s))
print(s[0], s[1:3])
print("拼" + "接")
```

输出：

```text
5 HELLO hello
H el
拼接
```

更多文本工具在标准库里（注意必须 `use` 之后才能直接用）：

```impor
use std.text
print(join(split("a,b,c", ","), "-"))
print(repeat("ab", 3))
print(pad_left("7", 3, "0"))
```

输出：

```text
a-b-c
ababab
007
```

### 集合工具

```impor
use std.collections
print(map([1, 2, 3], lambda x: x + 100))
print(filter([1, 2, 3, 4], lambda x: x > 2))
print(uniq([1, 1, 2, 3, 3]))
```

输出：

```text
[101, 102, 103]
[3, 4]
[1, 2, 3]
```

管道写法 `|>` 可以把左边当右边第一个参数，读起来更顺：

```impor
print([1, 2, 3] |> len)
```

输出：

```text
3
```

---

## 6. 五分钟：出错的时候

Impor 的异常要先用 `exception` 声明类型：

```impor
exception 余额不足

def 取钱(n)
    if n > 100
        raise 余额不足("余额只有 100")
    return n

try
    取钱(500)
catch 余额不足 e
    print("捕获:", e.msg)
print("程序继续")
```

输出：

```text
捕获: 余额只有 100
程序继续
```

三种 `catch` 写法：

| 写法 | 作用 |
|---|---|
| `catch e` | 接住任何异常 |
| `catch 类型 e` | 只接住这个类型 |
| `catch 类型, e` | 同上，逗号形式 |

没接住的异常会一路抛到顶层，由 CLI 打印成四段式诊断并给退出码 1。已知的内建错误也会被包装进来，所以 `catch e` 也能接住除零：

```impor
try
    print(1 / 0)
catch e
    print("接住了:", e.msg)
```

输出：

```text
接住了: division by zero
```

`assert` 是最省事的自检：

```impor
assert 1 + 1 == 2
print("断言通过")
```

输出：

```text
断言通过
```

断言失败会报 `E1007` 并以退出码 1 结束。

---

## 7. 五分钟：类与 struct

### 类

构造函数的名字是 **`__init__`**（不是 `init`）：

```impor
class 动物
    def __init__(名字)
        set self.名字 = 名字
    def 叫()
        return "..."

class 狗(动物)
    def 叫()
        return "汪"

var d = new 狗("旺财")
print(d.叫(), d.名字)
set d.岁数 = 3
print(d.岁数)
```

输出：

```text
汪 旺财
3
```

三个要点：

- `new` 会沿着继承链找 `__init__`，子类没写就用父类的。
- 方法里的 `self` 就是这个实例；`set self.x = v` 和 `self.x = v` 都能写属性。
- 属性必须在**构造时**先赋值，再去读；没赋值就读会得到 `E1006 实例无属性`，而不是 `None`。

### 只想装几个字段，用 struct

```impor
struct 点
    var x = 0
    var y = 0

var p = new 点(3, 4)
print(p.x, p.y)
```

输出：

```text
3 4
```

`struct` 体内只能写 `var 字段 = 默认值`，参数按声明顺序填入。它本质是自动生成了 `__init__` 的类，所以字段读写和继承规则都一样。

---

## 8. 五分钟：模块与标准库

### 自己拆文件

`工具.impor`：

```impor
def 打招呼(名)
    return "你好，" + 名

export 打招呼
```

`主程序.impor`：

```impor
import 工具
print(工具.打招呼("小明"))
```

输出：

```text
你好，小明
```

四条规则：

1. `import 模块` 绑定模块名，用 `模块.名字` 访问。
2. `import 模块 as 别名` 换名字。
3. `from 模块 import 名字` 只取一个符号。
4. 模块里写了 `export`，就进入严格模式：只有被 `export` 的符号对外可见。一个 `export` 都不写，则全部公开（兼容老脚本）。

### 标准库

内置标准库在 `impor/std/`，纯 Impor 写的，三种用法：

```impor
use std.mathx                      // 注入全部符号
print(gcd(12, 18), is_prime(7), fact(5))

import std.collections as coll     // 起别名
print(coll.map([1, 2], lambda x: x * 2))

import std.json as json            // 模块对象
print(json.stringify({"a": 1}))
```

输出：

```text
6 True 120
[2, 4]
{"a":1}
```

`use std` 可以一次拿到所有子模块对象，比如 `algo.sorted(...)`。完整清单见规范第 8.8 节。

---

## 9. 一分钟：文件与命令行参数

```impor
writeln("待办.txt", "买菜")
writeln("待办.txt", "写代码")

var 行们 = filelines("待办.txt")
for 行 in 行们
    print("读到:", 行)

print("参数:", args())
```

输出：

```text
读到: 买菜
读到: 写代码
参数: []
```

运行时带上参数：

```
python Impor.py run 程序.impor 甲 乙
```

则输出 `参数: ['甲', '乙']`。

常用文件函数：`writeln(路径, 文本)` 追加一行、`readln(路径)` 读一行、`filelines(路径)` 读成列表、`filemv(源, 目标)` 移动。

---

## 10. 收尾：一小时之后

### 常见错误码速查

| 码 | 含义 | 通常怎么改 |
|---|---|---|
| E1001 | 除零 | 判断分母 |
| E1002 | 类型不匹配 | 用 `to_str` / `to_num` 显式转换 |
| E1003 | 下标越界 | 检查 `len` 与下标 |
| E1006 | 实例无属性 | 在 `__init__` 里先赋值 |
| E1007 | 断言失败 | 看断言的条件 |
| E1008 | 变量未定义 | 拼写？作用域？ |
| E1009 | 改常量 | `readonly` 的值不能改 |
| E1012 | 整数溢出 | 超出 int64，用 `--big` 或换算法 |
| E2001 | 语法尚未实现 | 换成规范里的写法 |
| E2002 | 记号无法解析 | 上一行是否写完？括号是否配对？ |
| E2003 | 表达式缺失 | `=` 或 `return` 后面补值 |

完整列表：`docs/errors.md`。

### 三个练习（各 5 分钟）

1. 写一个程序，读 `args()` 里的第一个参数当文件名，统计这个文件有多少行。
2. 写 `class 栈`，有 `push(x)`、`pop()`、`is_empty()`，要求空栈 `pop` 时 `raise` 自定义异常。
3. 用 `use std.mathx` 打印 1 到 30 之间所有质数，再用 `|>` 把它们拼成一行。

### 去哪查

| 想知道 | 看哪里 |
|---|---|
| 语法细节 | `docs/语言规范.md` |
| 报错含义 | `docs/errors.md` |
| 版本号为什么是这几个数字 | `docs/版本口径.md` |
| 标准库有哪些函数 | `docs/语言规范.md` 第 8.8 节 |
| 能力边界到哪 | `docs/CAPABILITIES.md`、`docs/能力矩阵.md` |
| 怎么调试 | `python Impor.py run-dbg 程序.impor`，`h` 看帮助 |

---

## 附：这门语言现在**不**支持什么

写清楚，比让人踩坑强：

- 默认参数（`def f(a = 1)`）→ `E2007`
- 字符串插值（`"${名}"`、`f"{名}"`）→ 都不行，用 `+` 和 `to_str`
- `**` 幂运算 → 语法错误
- `//` 整除 → `//` 是注释，用 `div(a, b)`
- `=>` 简写 lambda → 用 `lambda x: 表达式`
- 类构造必须叫 `__init__`，写成 `init` 不会报错但也不会被 `new` 调用

最后一条尤其值得记：语言不会阻止你写 `init`，但 `new` 只认 `__init__`。这不是静默失败——读属性时 `E1006` 会立刻告诉你——但它是最常见的「为什么我的类没初始化」。