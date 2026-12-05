# merge_impor.ps1 - 把六件套拼接成 merged_all.impor（替代 remake_merged.py，不依赖 CPython）
# 用法: pwsh -File merge_impor.ps1
$ROOT = "C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.16.0"
$HERE = Join-Path $ROOT "selfhost\n64_front"
$N64C = Join-Path $ROOT "selfhost\n64c"

$order = @(
  (Join-Path $N64C "n64c_asm.impor"),
  (Join-Path $N64C "n64c_pe.impor"),
  (Join-Path $N64C "n64c_codegen.impor"),
  (Join-Path $HERE "n64_lexer.impor"),
  (Join-Path $HERE "n64_parser.impor"),
  (Join-Path $HERE "n64_main.impor")
)

$parts = foreach ($p in $order) {
  $t = [System.IO.File]::ReadAllText($p)
  # 归一化为 LF（与 Python 文本模式的 universal newlines 行为一致）
  $t = $t -replace "`r`n", "`n"
  $t = $t -replace "`r", "`n"
  # 统一写成 CRLF，与 CPython 文本模式写盘的结果保持一致
  $t = $t -replace "`n", "`r`n"
  $t
}

$merged = ($parts -join "`r`n")
$out = Join-Path $HERE "merged_all.impor"
$enc = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($out, $merged, $enc)

$bytes = [System.IO.File]::ReadAllBytes($out).Length
$lines = ([regex]::Matches($merged, "`n")).Count + 1
"merged_all bytes $bytes lines $lines"
