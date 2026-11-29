# apps/impor_bench/rss_sample.ps1 — RSS / 长稳采样器（唯一一处“测量脚本出 .impor”的桥）
#
# 为什么需要它：FFI 只能写内存、读不回进程内存结构，Impor 语言内拿不到
# PROCESS_MEMORY_COUNTERS。产品代码仍是 .impor；这里只做外部读数与落盘。
#
# 用法（由驱动拉起，一般不手动跑）：
#   powershell -NoProfile -File rss_sample.ps1 -TargetPid <pid> -Minutes 120 `
#       -OutCsv <rss_soak.csv>
#
# 每 15 秒一条：时间戳、served/errors/active/rejected、WorkingSet64、RSS(MB)。

param(
    [Parameter(Mandatory = $true)][int]$TargetPid,
    [int]$Minutes = 120,
    [string]$OutCsv
)

$ErrorActionPreference = 'Continue'
$dir = Split-Path $OutCsv -Parent
if ($dir -and -not (Test-Path $dir)) {
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
}

"ts,served,errors,active,rejected,working_set_bytes,rss_mb" | Out-File -FilePath $OutCsv -Encoding utf8
$end = (Get-Date).AddMinutes($Minutes)

while ((Get-Date) -lt $end) {
    $p = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
    if (-not $p) {
        "$(Get-Date -Format o),PROCESS_GONE,,,,,," | Add-Content $OutCsv
        break
    }
    $ws = $p.WorkingSet64
    $served = ''; $errors = ''; $active = ''; $rejected = ''
    try {
        $j = Invoke-RestMethod -Uri 'http://127.0.0.1:18101/admin/stats' -TimeoutSec 5
        $served = $j.stats.served
        $errors = $j.stats.errors
        $active = $j.stats.active
        $rejected = $j.stats.rejected
    } catch { }
    $row = "{0},{1},{2},{3},{4},{5},{6:N2}" -f `
        (Get-Date -Format o), $served, $errors, $active, $rejected, $ws, ($ws / 1MB)
    $row | Add-Content $OutCsv
    Start-Sleep -Seconds 15
}
