# 部署：nginx 收 TLS，Impor 只发明文（保姆级）

分工很明确：**Impor 负责内容与二进制字节，nginx 负责 TLS/证书/端口暴露**。
Impor 端不做 TLS —— 在纯 `.impor` 里手写 TLS 握手不值当，交给现成的 nginx 更稳。

## 0. 准备（一次性）

1. 下载 Windows 版 nginx（本机实测用的是 1.26.2）：

   ```powershell
   $ProgressPreference = 'SilentlyContinue'
   New-Item -ItemType Directory -Force C:\nginx | Out-Null
   Invoke-WebRequest -Uri "https://nginx.org/download/nginx-1.26.2.zip" -OutFile C:\nginx\nginx.zip
   Expand-Archive -LiteralPath C:\nginx\nginx.zip -DestinationPath C:\nginx -Force
   ```

   解压后在 `C:\nginx\nginx-1.26.2\`，下面用 `$root` 指它：

   ```powershell
   $root = "C:\nginx\nginx-1.26.2"
   ```

2. 生成自签证书（本脚本已随包提供，无需 openssl，也不需要管理员）：

   ```powershell
   powershell -ExecutionPolicy Bypass -File apps\impor_binhttp\deploy\make-cert.ps1 -OutDir "$root\conf"
   ```

   会得到 `impor.crt` 与 `impor.key`（RSA 2048，3 年有效）。上线请换成 CA 签发的正式证书。

3. 写配置：把 `deploy\nginx.conf.template` 里的 `__NGINX_ROOT__` 换成 `C:/nginx/nginx-1.26.2`（**正斜杠**），存成 `$root\conf\impor.conf`。

   > 坑：`ssl_certificate` 写相对路径会被再拼一次 `conf/`，变成 `conf/conf/impor.crt`，nginx 直接 emerg 退出。**必须写绝对路径。**

## 1. 起服务

```powershell
# 终端 A：Impor 明文服务（只绑 127.0.0.1:18100）
cd "C:\Users\41482\Desktop\总Impor文件\ImporWorkAI\Impor 5.2.0"
python Impor.py run apps\impor_binhttp\server.impor

# 终端 B：nginx
Start-Process -FilePath "$root\nginx.exe" -ArgumentList "-p","$root","-c","conf/impor.conf" -WorkingDirectory $root
```

打开 <https://127.0.0.1:8443/> —— 自签证书会提示不安全，点“继续访问”即可。

## 2. 验收（本机实测结果，2026-11-29）

```powershell
Invoke-WebRequest -Uri "https://127.0.0.1:8443/shot.png" -OutFile C:\TempShots\tls.png -SkipCertificateCheck
```

```text
HTTPS 收到 20798B  sha一致=True          # 与 apps\impor_binhttp\public\shot.png 完全相同
bytes.bin 经 TLS 长度=256 末4=fc fd fe ff  # 含 0x00 的 256 字节全通
```

nginx 访问日志也能对上：

```text
127.0.0.1 - - [29/Nov/2026:08:52:43 +0800] "GET /shot.png HTTP/1.1" 200 20798
127.0.0.1 - - [29/Nov/2026:08:52:43 +0800] "GET /bytes.bin HTTP/1.1" 200 256
```

## 3. 停与查

```powershell
# 停 nginx（Windows 上没有 systemd，直接停进程）
Get-Process nginx | Stop-Process -Force
# 看日志
Get-Content "$root\logs\error.log" -Tail 20
Get-Content "$root\logs\access.log" -Tail 20
```

## 4. 上线要改的三处

1. `listen 8443 ssl` → 正式端口（80/443 需要管理员权限的服务方式，或前置云厂商 LB）。
2. `server_name localhost` → 你的域名。
3. 自签证书换成 CA 证书；并把 `deploy\make-cert.ps1` 只当本地调试用。

## 为什么不直接让 Impor 做 TLS

- 纯 `.impor` 手写 TLS 1.2/1.3 握手 = 上千行 + 大量大数运算，收益是“少一个进程”，成本远高于收益。
- nginx 侧顺带解决了：连接复用、超时、限流、日志、证书轮换、HTTP/2。
- 边界因此很清楚：**Impor = 业务与字节，nginx = 传输安全。**
