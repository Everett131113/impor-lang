# imcc.ps1 —— Impor 原生编译器的一步式外壳
# 用法： .\imcc.ps1 目标.impor [-o 输出.exe] [-c]
# 原理： build\imcc.exe 用 Impor 自己把 .impor 翻成 C（原生后端不能调 system），
#        这里再用仓库自带 tcc 把 .c 编成 .exe。

param(
    [Parameter(Mandatory=$true, Position=0)][string]$Target,
    [string]$Output = "",
    [switch]$OnlyC
)

$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$imcc = Join-Path $root "build\imcc.exe"
$tcc  = Join-Path $root "impor\tcc\win32\tcc.exe"

if (-not (Test-Path $imcc)) { throw "找不到 $imcc，请先构建：Impor.py build selfhost\imcc\imcc.impor -o build\imcc.exe --cc tcc -O2" }

if ($OnlyC) {
    & $imcc $Target -c
    exit $LASTEXITCODE
}

$base = $Target
if ($base.EndsWith(".impor")) { $base = $base.Substring(0, $base.Length - 6) }
$cfile = "$base.imcc.c"
$exe = if ($Output -ne "") { $Output } else { "$base.exe" }

& $imcc $Target
if ($LASTEXITCODE -ne 0) { Write-Error "imcc 生成 C 失败"; exit 1 }

& $tcc $cfile -o $exe
if ($LASTEXITCODE -ne 0) { Write-Error "tcc 编译失败，C 源码保留在 $cfile"; exit 1 }

Write-Output "已生成 $exe"
