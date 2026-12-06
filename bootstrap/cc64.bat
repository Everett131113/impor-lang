@echo off
rem cc64.bat - C compiler entry for the self-host chain (rev 5.27)
rem
rem Why: a 32-bit tcc product has a 2GB user address space, and the Impor
rem compiler peaks above that while compiling its own seed (MemoryError E1013).
rem Order: 64-bit gcc in PATH -> bundled 64-bit tcc -> bundled 32-bit tcc.
rem The bundled x86_64-win32-tcc.exe also emits 64-bit PE (machine 0x8664),
rem so it removes the 2GB wall without needing gcc installed.
rem
rem IMPORTANT: keep this file ASCII-only. cmd.exe reads .bat in the OEM
rem codepage; UTF-8 Chinese comments get mis-split and executed as commands.
rem
rem Usage (tcc-compatible): cc64.bat out2.c -o out2.exe
setlocal
where gcc >nul 2>nul
if errorlevel 1 goto try_tcc64
gcc -std=c99 -O0 -o "%~3" "%~1"
exit /b %errorlevel%
:try_tcc64
if exist "%~dp0..\impor\tcc\win32\x86_64-win32-tcc.exe" goto tcc64
goto fallback
:tcc64
"%~dp0..\impor\tcc\win32\x86_64-win32-tcc.exe" %*
exit /b %errorlevel%
:fallback
"%~dp0..\impor\tcc\win32\tcc.exe" %*
exit /b %errorlevel%