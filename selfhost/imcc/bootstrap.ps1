# bootstrap.ps1 —— imcc 的纯 Impor 自举验证（不依赖 Python）
# 种子：build\imcc.exe（已经能自给自足的那一版）
#   1) 种子编 imcc.impor → C1 → tcc → build\imcc2.exe
#   2) imcc2 编 imcc.impor → C2 → tcc → build\imcc3.exe
#   3) imcc3 编 imcc.impor → C3 → tcc → build\imcc4.exe
#   4) 校验 C2 == C3 且 imcc3 == imcc4（字节级），即不动点成立
# 每一步都检查退出码，任何一步失败立刻报错退出（不再"假通过"）。

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$tcc  = Join-Path $root "impor\tcc\win32\tcc.exe"
$src  = Join-Path $PSScriptRoot "imcc.impor"
$cfile = Join-Path $PSScriptRoot "imcc.imcc.c"
$seed = Join-Path $root "build\imcc.exe"
$tmp  = Join-Path $env:TEMP "imcc_boot"
New-Item -ItemType Directory -Force -Path $tmp | Out-Null

function Invoke-Step {
    param([string]$Compiler, [string]$OutExe, [string]$Tag, [string]$CopyC)
    if (-not (Test-Path $Compiler)) { throw "找不到编译器：$Compiler" }
    if (Test-Path $cfile) { Remove-Item $cfile -Force }
    & $Compiler $src -o $OutExe | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "[$Tag] $Compiler 编译失败（退出码 $LASTEXITCODE）" }
    if (-not (Test-Path $cfile)) { throw "[$Tag] 没有生成 $cfile" }
    if ($CopyC -ne "") { Copy-Item $cfile $CopyC -Force }
    & $tcc $cfile -o $OutExe
    if ($LASTEXITCODE -ne 0) { throw "[$Tag] tcc 编译失败（退出码 $LASTEXITCODE）" }
    if (-not (Test-Path $OutExe)) { throw "[$Tag] 没有生成 $OutExe" }
    Write-Output ("[{0}] OK → {1} ({2:N0} 字节)" -f $Tag, (Split-Path -Leaf $OutExe), (Get-Item $OutExe).Length)
}

Write-Output "== imcc 纯 Impor 自举 =="
Invoke-Step $seed (Join-Path $root "build\imcc2.exe") "1/4 种子编自己" (Join-Path $tmp "C1.c")
Invoke-Step (Join-Path $root "build\imcc2.exe") (Join-Path $root "build\imcc3.exe") "2/4 imcc2 编自己" (Join-Path $tmp "C2.c")
Invoke-Step (Join-Path $root "build\imcc3.exe") (Join-Path $root "build\imcc4.exe") "3/4 imcc3 编自己" (Join-Path $tmp "C3.c")

Write-Output "[4/4] 不动点校验 ..."
$hC1 = (Get-FileHash (Join-Path $tmp "C1.c") -Algorithm SHA256).Hash
$hC2 = (Get-FileHash (Join-Path $tmp "C2.c") -Algorithm SHA256).Hash
$hC3 = (Get-FileHash (Join-Path $tmp "C3.c") -Algorithm SHA256).Hash
$hE3 = (Get-FileHash (Join-Path $root "build\imcc3.exe") -Algorithm SHA256).Hash
$hE4 = (Get-FileHash (Join-Path $root "build\imcc4.exe") -Algorithm SHA256).Hash

$okC = ($hC2 -eq $hC3)
$okE = ($hE3 -eq $hE4)
if ($okC -and $okE) {
    $size = (Get-Item (Join-Path $root "build\imcc3.exe")).Length
    Write-Output ("自举不动点达成：C2 == C3，imcc3 == imcc4，imcc3.exe = {0:N0} 字节" -f $size)
    if ($hC1 -ne $hC2) {
        Write-Output "提示：C1 与 C2 不同（种子版本与源码不一致），用 imcc3/imcc4 作为正式编译器即可。"
    }
    exit 0
}
Write-Warning ("不动点未达成：C2==C3? {0} ; imcc3==imcc4? {1}" -f $okC, $okE)
exit 1
