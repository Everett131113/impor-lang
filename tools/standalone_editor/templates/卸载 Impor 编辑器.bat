@echo off
chcp 65001 >nul
setlocal
set "DIR=%~dp0"
echo ============================================
echo  卸载 Impor 编辑器（独立版）
echo  安装目录：%DIR%
echo ============================================
echo.

echo [1/3] 关闭正在运行的编辑器...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" | Where-Object { $_.CommandLine -like '*ImporEditor*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }" >nul 2>&1

echo [2/3] 删除桌面快捷方式...
del "%USERPROFILE%\Desktop\Impor 编辑器 (独立版).lnk" >nul 2>&1

echo [3/3] 删除安装目录...
echo     （个人设置 C:\Users\%USERNAME%\.impor_studio.json 会保留，需要一起清掉请手动删除）
cd /d "%TEMP%"
start "" /min cmd /c "ping -n 3 127.0.0.1 >nul & rd /s /q %DIR%"
echo.
echo 卸载完成。此窗口 3 秒后自动关闭。
ping -n 4 127.0.0.1 >nul
exit /b 0
