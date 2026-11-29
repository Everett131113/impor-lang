# apps/impor_supervise — 纯 .impor 的进程守护（v5.13.0）

给 `apps/impor_httpbin` 当「长期跑」的那根绳：探活、卡死判定、退避重启、优雅停机，全部在一个 `.impor` 里。

## 跑

```powershell
cd "C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
Remove-Item apps\impor_supervise\stop.flag -ErrorAction SilentlyContinue
python Impor.py run apps\impor_supervise\supervisor.impor
```

它会拉起 `python -u Impor.py run apps/impor_httpbin/server.impor`，然后每 1.5 秒 `GET /healthz`。

## 行为

| 情况 | 动作 |
| --- | --- |
| 探活连续失败 6 次 | 判卡死 → 硬杀 |
| 子进程消失 | 退避重启（1s 起翻倍，封顶 15s；最多 20 次） |
| 写 `apps/impor_supervise/stop.flag` | 先给子进程写它的 `stopfile` 劝退，等 10s 仍未退则硬杀，最后守护自己退出 |

硬杀只匹配命令行里含 `apps/impor_httpbin/server.impor` 的 python，不会误杀别的 python 进程。
启动时会用 PowerShell 先清掉残留的 `stop.flag`，避免上一轮的信号把这一轮直接停掉。

## 实测

- 杀掉两个子进程 pid → 日志出现「子进程不在了，第 1 次重启，等 1000ms」，**6 秒内恢复 200**
- 写守护 `stop.flag` → 「收到停机信号 → 劝退子进程 → httpdbin 已停机（共处理 8 个请求，错误 0 次）→ 子进程退出（退出码 0）→ 守护退出」，端口释放、无残留 python

## 为什么不用 `CreateProcessW`

FFI 只能写内存、读不回内存，拿不到 `PROCESS_INFORMATION` 里的 pid/句柄，所以改成
「`thread_spawn` 里阻塞跑 `system(...)` + `thread_alive(th)` 判死活」。这是刻意的取舍，不是遗漏。
