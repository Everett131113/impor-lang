@echo off
rem Rebuild the binding DLL (x64). Requires a 64-bit gcc on PATH.
rem On this machine: C:\Program Files (x86)\Dev-Cpp\MinGW64\bin\gcc.exe
setlocal
cd /d "%~dp0"

where gcc >nul 2>nul
if errorlevel 1 (
  echo [ERROR] gcc not found on PATH. Add the 64-bit gcc bin directory to PATH first.
  exit /b 1
)

echo Compiling impor_bind_socket.c -^> impor_bind_socket.dll ...
gcc -shared -O2 -Wall -o impor_bind_socket.dll impor_bind_socket.c -lws2_32
if errorlevel 1 (
  echo [FAILED] compile error.
  exit /b 1
)
echo [OK] impor_bind_socket.dll rebuilt.
dir /b impor_bind_socket.dll
endlocal