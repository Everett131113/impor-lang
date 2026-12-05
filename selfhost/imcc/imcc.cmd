@echo off
rem imcc.cmd —— Impor 原生编译器的命令行外壳
rem 用法： imcc.cmd 目标.impor [-o 输出.exe] [-c]
rem 原理： build\imcc.exe 只生成 .c（原生后端不能调 system），这里再用仓库自带 tcc 编成 exe。

setlocal
set ROOT=%~dp0..
set IMCC=%ROOT%\build\imcc.exe
set TCC=%ROOT%\impor\tcc\win32\tcc.exe

if "%~1"=="" (
  echo 用法：imcc.cmd 目标.impor [-o 输出.exe] [-c]
  exit /b 1
)

if /I "%~2"=="-c" (
  "%IMCC%" %*
  exit /b %ERRORLEVEL%
)

for /f "delims=" %%A in ('"%IMCC%" %*') do set OUTLINE=%%A
if not "%ERRORLEVEL%"=="0" (
  echo %OUTLINE%
  exit /b 1
)
echo %OUTLINE%

rem OUTLINE 形如：OK <cfile> <exe>
for /f "tokens=2,3" %%B in ("%OUTLINE%") do (
  set CF=%%B
  set EX=%%C
)

"%TCC%" "%CF%" -o "%EX%"
if not "%ERRORLEVEL%"=="0" (
  echo tcc 编译失败，C 源码保留在 %CF%
  exit /b 1
)
echo 已生成 %EX%
exit /b 0
