@echo off
setlocal
set "IMPOR_CALLER_CWD=%CD%"
cd /d "%~dp0"
if exist "%~dp0ImporPortable.exe" goto portable
echo [error] ImporPortable.exe not found & exit /b 1
exit /b
:portable
"%~dp0ImporPortable.exe" %*
exit /b
