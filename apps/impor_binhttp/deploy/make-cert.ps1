# 自签证书生成（Windows PowerShell，无需管理员）
# 用法：powershell -ExecutionPolicy Bypass -File make-cert.ps1 -OutDir C:\nginx\conf
param(
    [string]$OutDir = "C:\nginx\conf",
    [string[]]$DnsName = @("127.0.0.1", "impor.local")
)

New-Item -ItemType Directory -Force $OutDir | Out-Null

$cert = New-SelfSignedCertificate `
    -DnsName $DnsName `
    -CertStoreLocation "Cert:\CurrentUser\My" `
    -NotAfter (Get-Date).AddYears(3) `
    -KeyAlgorithm RSA -KeyLength 2048 -KeyExportPolicy Exportable `
    -Subject "CN=Impor Local TLS"

$crt = "-----BEGIN CERTIFICATE-----`n" + [Convert]::ToBase64String($cert.RawData, 'InsertLineBreaks') + "`n-----END CERTIFICATE-----`n"
[System.IO.File]::WriteAllText((Join-Path $OutDir "impor.crt"), $crt)

$rsa = [System.Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($cert)
$key = "-----BEGIN PRIVATE KEY-----`n" + [Convert]::ToBase64String($rsa.ExportPkcs8PrivateKey(), 'InsertLineBreaks') + "`n-----END PRIVATE KEY-----`n"
[System.IO.File]::WriteAllText((Join-Path $OutDir "impor.key"), $key)

Write-Host "已生成：$OutDir\impor.crt 与 $OutDir\impor.key（有效期 3 年）"
