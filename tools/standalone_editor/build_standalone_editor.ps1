# 重建 Impor 编辑器（独立版）
#
# 作用：把当前主工作树的 Impor 代码 + 一套私有 Python 运行时，重新打包成
#       「脱离 Impor 目录、脱离 D:\编程软件\python3.11」的独立软件。
#
# 用法（在主工作树任意位置）：
#   powershell -ExecutionPolicy Bypass -File tools\standalone_editor\build_standalone_editor.ps1
#   加 -RebuildRuntime 可连运行时一起重做（平时不用，Python 没变就不必）
#   加 -SkipShortcut 则不动桌面快捷方式
#
[CmdletBinding()]
param(
    [string]$Target   = "$env:LOCALAPPDATA\Impor\ImporEditor",
    [string]$PySource = 'D:\编程软件\python3.11',
    [switch]$RebuildRuntime,
    [switch]$SkipShortcut
)

$ErrorActionPreference = 'Stop'
$Here     = $PSScriptRoot
$TreeRoot = Split-Path -Parent (Split-Path -Parent $Here)
$Version  = (Get-Content -LiteralPath (Join-Path $TreeRoot 'VERSION') -Raw).Trim()
$App      = Join-Path $Target 'app'
$Rt       = Join-Path $Target 'runtime\python311'
$ExeName  = 'Impor 编辑器.exe'

Write-Host "== 重建 Impor 编辑器（独立版）=="
Write-Host "树根 : $TreeRoot"
Write-Host "版本 : $Version"
Write-Host "目标 : $Target"

if (-not (Test-Path -LiteralPath (Join-Path $TreeRoot 'impor\editor.py'))) {
    throw "没找到 impor\editor.py，脚本应放在 <树根>\tools\standalone_editor\ 下。"
}

# 0. 停掉正在跑的实例，避免文件占用
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -like '*ImporEditor*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

New-Item -ItemType Directory -Force -Path $Target, (Join-Path $Target 'launcher') | Out-Null

# 1. 私有运行时（默认只在缺失时复制）
if ($RebuildRuntime -or -not (Test-Path -LiteralPath (Join-Path $Rt 'pythonw.exe'))) {
    if (-not (Test-Path -LiteralPath (Join-Path $PySource 'pythonw.exe'))) {
        throw "找不到 Python 运行时源：$PySource"
    }
    Write-Host "[1/5] 复制私有运行时 ..."
    if (Test-Path -LiteralPath $Rt) { Remove-Item -LiteralPath $Rt -Recurse -Force }
    robocopy $PySource $Rt /E /XD site-packages __pycache__ /NFL /NDL /NJH /NJS /MT:16 /R:1 /W:1 | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy 运行时失败（$LASTEXITCODE）" }
    foreach ($t in @('Doc','Scripts','include','Tools','~cripts','share','libs','Lib\test','Lib\ensurepip','Lib\lib2to3','Lib\idlelib','Lib\distutils')) {
        $p = Join-Path $Rt $t
        if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue }
    }
    foreach ($f in @('ffmpeg.exe','NEWS.txt')) {
        $p = Join-Path $Rt $f
        if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Force }
    }
    Get-ChildItem -LiteralPath $Rt -Recurse -Directory -Filter __pycache__ -ErrorAction SilentlyContinue |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
} else {
    Write-Host "[1/5] 运行时已存在，跳过（要重做加 -RebuildRuntime）"
}

# 2. Impor 代码快照
Write-Host "[2/5] 复制 Impor 代码快照 ..."
if (Test-Path -LiteralPath $App) { Remove-Item -LiteralPath $App -Recurse -Force }
robocopy $TreeRoot $App /E `
    /XD __pycache__ .git build dist .impor-cache bench benchmarks conformance demos site tests .github .impor bootstrap `
    /XF *.exe *.spec *.zip *.vsix *.sha256 *_out*.txt out*.c testout.txt imporc_args.txt mlp_model.ia `
    /NFL /NDL /NJH /NJS /MT:8 /R:1 /W:1 | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy 代码快照失败（$LASTEXITCODE）" }

# 2b. 补回编辑器/编译器需要的二进制（上一步按 *.exe 排除了）
$bins = @(
    'impor\imporc.exe',
    'impor\tcc\win32\tcc.exe',
    'impor\tcc\win32\x86_64-win32-tcc.exe'
)
foreach ($b in $bins) {
    $src = Join-Path $TreeRoot $b
    $dst = Join-Path $App $b
    if (-not (Test-Path -LiteralPath $src)) { throw "缺少必要文件：$b" }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dst) | Out-Null
    Copy-Item -LiteralPath $src -Destination $dst -Force
}

# 3. 编译独立启动器
Write-Host "[3/5] 编译启动器 ..."
$csSrc = Join-Path $Here 'ImporEditorLauncher.cs'
if (-not (Test-Path -LiteralPath $csSrc)) { throw "缺少启动器源码：$csSrc" }
$cs = [IO.File]::ReadAllText($csSrc, (New-Object Text.UTF8Encoding($false)))
$cs = [regex]::Replace($cs, 'AssemblyVersion\("[^"]+"\)',              "AssemblyVersion(`"$Version.0`")")
$cs = [regex]::Replace($cs, 'AssemblyFileVersion\("[^"]+"\)',          "AssemblyFileVersion(`"$Version.0`")")
$cs = [regex]::Replace($cs, 'AssemblyInformationalVersion\("[^"]+"\)', "AssemblyInformationalVersion(`"$Version`")")
$csDst = Join-Path $Target 'launcher\ImporEditorLauncher.cs'
[IO.File]::WriteAllText($csDst, $cs, (New-Object Text.UTF8Encoding($true)))

$csc = @(
    'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe',
    'C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe'
) | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $csc) { throw '找不到系统自带的 csc.exe（.NET Framework 4.x）' }

$exePath = Join-Path $Target $ExeName
& $csc /nologo /target:winexe /platform:anycpu /codepage:65001 /optimize+ `
    /win32icon:"$(Join-Path $App 'impor-lang.ico')" /out:"$exePath" $csDst
if ($LASTEXITCODE -ne 0) { throw "csc 编译失败（$LASTEXITCODE）" }

# 4. 说明与卸载脚本
Write-Host "[4/5] 写入说明与卸载脚本 ..."
$tpl = Join-Path $Here 'templates'
if (Test-Path -LiteralPath $tpl) {
    Copy-Item -Path (Join-Path $tpl '*') -Destination $Target -Force
}

# 5. 桌面快捷方式
if (-not $SkipShortcut) {
    Write-Host "[5/5] 刷新桌面快捷方式 ..."
    $sh = New-Object -ComObject WScript.Shell
    $lnkPath = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Impor 编辑器 (独立版).lnk'
    $lnk = $sh.CreateShortcut($lnkPath)
    $lnk.TargetPath       = $exePath
    $lnk.WorkingDirectory = $Target
    $lnk.IconLocation     = "$exePath,0"
    $lnk.Description      = "Impor (I++) $Version 独立版编辑器（自带运行时，不依赖外部 Python）"
    $lnk.Save()
    Write-Host "       $lnkPath"
}

# 6. 自检
Write-Host "== 自检 =="
$py = Join-Path $Rt 'python.exe'
$env:PYTHONPATH = $App
& $py "$App\Impor.py" version
$appSize = (Get-ChildItem -LiteralPath $App -Recurse -File | Measure-Object -Sum Length).Sum
$rtSize  = (Get-ChildItem -LiteralPath $Rt  -Recurse -File | Measure-Object -Sum Length).Sum
Write-Host ("app      : {0:N1} MB" -f ($appSize / 1MB))
Write-Host ("runtime  : {0:N1} MB" -f ($rtSize  / 1MB))
Write-Host ("启动器   : {0:N0} 字节" -f (Get-Item -LiteralPath $exePath).Length)
Write-Host "完成。双击桌面「Impor 编辑器 (独立版)」即可使用。"
