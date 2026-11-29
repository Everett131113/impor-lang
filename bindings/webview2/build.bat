@echo off
setlocal
cd /d "%~dp0"
set CSC=C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe
if not exist "%CSC%" (
    echo [FAIL] csc.exe not found: %CSC%
    exit /b 1
)
for %%F in (Microsoft.Web.WebView2.Core.dll Microsoft.Web.WebView2.WinForms.dll WebView2Loader.dll) do (
    if not exist "%%F" (
        echo [FAIL] missing %%F  - copy it from the WebView2 nuget package
        exit /b 1
    )
)
echo rebuilding impor_webview_host.exe ...
"%CSC%" /nologo /target:winexe /platform:x64 /optimize+ /out:impor_webview_host.exe ^
    /r:System.dll /r:System.Core.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll ^
    /r:Microsoft.Web.WebView2.Core.dll /r:Microsoft.Web.WebView2.WinForms.dll ^
    impor_webview_host.cs
if errorlevel 1 (
    echo [FAIL] csc build failed
    exit /b 1
)
echo [OK] impor_webview_host.exe rebuilt
dir /-c impor_webview_host.exe | findstr impor_webview_host
