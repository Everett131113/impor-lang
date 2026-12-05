# Impor 启动耗时基准（PowerShell 7）
# 用法：
#   pwsh -NoProfile -File tools\bench_startup.ps1                       # 默认测桌面快捷方式指向的 exe
#   pwsh -NoProfile -File tools\bench_startup.ps1 -Runs 5                # 跑 5 次
#   pwsh -NoProfile -File tools\bench_startup.ps1 -Exe "D:\path\a.exe"   # 指定 exe
#
# 口径：从 Start-Process 发出，到「出现一个有标题的顶层窗口」为止（毫秒）。
#       窗口句柄归属可能是启动器本身，也可能是它拉起的 pythonw/impor 子进程，两者都算。
param(
    [string]$Exe = "C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.16.0\Impor编辑器.exe",
    [string]$Arguments = "",
    [string]$WorkDir = "",
    [int]$Runs = 3,
    [int]$TimeoutSec = 60,
    [string]$WinName = "python|Impor",
    [hashtable]$Env = @{}
)

$results = @()

for ($i = 1; $i -le $Runs; $i++) {
    foreach ($k in $Env.Keys) { Set-Item -Path "Env:$k" -Value $Env[$k] }

    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    if ($WorkDir) {
        $p = Start-Process -FilePath $Exe -ArgumentList $Arguments -WorkingDirectory $WorkDir -PassThru
    } else {
        $p = Start-Process -FilePath $Exe -ArgumentList $Arguments -PassThru
    }
    $t0 = Get-Date
    $deadline = $t0.AddSeconds($TimeoutSec)
    $win = $null
    $procSeen = $null
    while ((Get-Date) -lt $deadline) {
        $procs = [System.Diagnostics.Process]::GetProcessesByName("pythonw")
        if (-not $procSeen -and $procs.Count -gt 0) { $procSeen = $sw.Elapsed.TotalMilliseconds }
        foreach ($q in $procs) {
            if ($q.MainWindowHandle -ne 0 -and $q.MainWindowTitle -ne "") { $win = $q; break }
        }
        if ($win) { break }
        Start-Sleep -Milliseconds 2
    }
    $sw.Stop()
    $ms = [math]::Round($sw.Elapsed.TotalMilliseconds, 0)
    if ($win) {
        Write-Host ("run {0}: {1,6} ms  (pythonw 进程出现于 {2} ms · 标题 '{3}')" -f `
            $i, $ms, [math]::Round($procSeen, 0), $win.MainWindowTitle)
        $results += $ms
    } else {
        Write-Host ("run {0}: 超时 {1}s 内未见窗口" -f $i, $TimeoutSec)
    }

    # 收尾：结束本次拉起的进程（含启动器与它拉起的子进程）
    Get-Process -ErrorAction SilentlyContinue | Where-Object {
        $_.StartTime -ge $t0.AddSeconds(-2) -and ($_.ProcessName -match "Impor|python")
    } | ForEach-Object { try { $_.Kill() } catch {} }
    foreach ($k in $Env.Keys) { Remove-Item -Path "Env:$k" -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
}

if ($results.Count -gt 0) {
    $sorted = $results | Sort-Object
    $median = $sorted[[int][math]::Floor($sorted.Count / 2)]
    Write-Host ""
    Write-Host ("样本 {0} 次 | 最快 {1} ms | 中位 {2} ms | 最慢 {3} ms" -f `
        $results.Count, $sorted[0], $median, $sorted[-1])
}