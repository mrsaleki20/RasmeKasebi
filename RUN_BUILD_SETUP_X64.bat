@echo off
chcp 65001 >nul
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0BUILD_WINDOWS_RELEASE.ps1" -Architecture x64
set BUILD_EXIT=%ERRORLEVEL%
echo.
if not "%BUILD_EXIT%"=="0" echo ساخت با خطا متوقف شد. کد: %BUILD_EXIT%
if "%BUILD_EXIT%"=="0" echo ساخت پایان یافت. پوشه installer_output را بررسی کنید.
pause
exit /b %BUILD_EXIT%
