@echo off
chcp 65001 >nul
cd /d "%~dp0"
if "%~1"=="" (
  build\tui_editor.exe
) else (
  build\tui_editor.exe "%~1"
)
