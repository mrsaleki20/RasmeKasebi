@echo off
setlocal
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo Python bulunamadi. Run this from the project's Python environment.
  pause
  exit /b 2
)
python tools\check_almas_service_connection.py
set RESULT=%ERRORLEVEL%
echo.
pause
exit /b %RESULT%
