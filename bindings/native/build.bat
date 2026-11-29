@echo off
setlocal
cd /d "%~dp0"
set TCC=..\..\impor\tcc\win32\x86_64-win32-tcc.exe
set TCCLIB=..\..\impor\tcc\win32\lib
if not exist "%TCC%" (
    echo [FAIL] tcc not found: %TCC%
    exit /b 1
)
echo rebuilding impor_native.dll ...
rem tcc only ships kernel32/user32/gdi32/msvcrt def files; comdlg32/shell32 def are local
rem -rdynamic is required, otherwise exported symbols cannot be found after loading
"%TCC%" -shared -rdynamic -o impor_native.dll impor_native.c "%TCCLIB%\kernel32.def" "%TCCLIB%\user32.def" "%TCCLIB%\gdi32.def" comdlg32.def shell32.def
if errorlevel 1 (
    echo [FAIL] tcc build failed
    exit /b 1
)
echo [OK] impor_native.dll rebuilt
dir /-c impor_native.dll
