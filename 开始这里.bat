@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "%~dp0ImporPortable.exe" goto use_portable
echo [error] Impor.py 已移除，本工程不再包含任何 .py 文件，请用 ImporPortable.exe 或 selfhost\n64c\n64c.exe
goto after_run
:use_portable
"%~dp0ImporPortable.exe" run "examples\quickstart\hello.impor"
:after_run
type "examples\quickstart\_welcome.txt"
pause
