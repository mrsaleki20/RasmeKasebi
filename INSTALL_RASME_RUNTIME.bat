@echo off
setlocal EnableExtensions DisableDelayedExpansion
for %%I in ("%~dp0.") do set "APP_ROOT=%%~fI"
cd /d "%APP_ROOT%" || goto :FAILED
set "VENV=%APP_ROOT%\.venv_rasme"
set "VENV_PY=%VENV%\Scripts\python.exe"
set "BOOTSTRAP_PY="

echo ============================================================
echo RASME KASEBI - PYTHON 3.8 RUNTIME SETUP
echo ============================================================
echo Source: %APP_ROOT%
echo This creates only .venv_rasme inside the source folder.
echo It does not access or modify customer databases, licenses, keys, tokens, or transfer locks.
echo.

if exist "%VENV_PY%" goto :INSTALL_PACKAGES
if exist "%VENV%" goto :BROKEN_VENV

where py.exe >nul 2>&1
if not errorlevel 1 (
  py -3.8 -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3,8) and sys.maxsize > 2**32 else 1)" >nul 2>&1
  if not errorlevel 1 (
    py -3.8 -m venv "%VENV%"
    if errorlevel 1 goto :FAILED
    goto :INSTALL_PACKAGES
  )
)

if defined LOCALAPPDATA if exist "%LOCALAPPDATA%\Programs\Python\Python38\python.exe" (
  "%LOCALAPPDATA%\Programs\Python\Python38\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3,8) and sys.maxsize > 2**32 else 1)" >nul 2>&1
  if not errorlevel 1 (
    "%LOCALAPPDATA%\Programs\Python\Python38\python.exe" -m venv "%VENV%"
    if errorlevel 1 goto :FAILED
    goto :INSTALL_PACKAGES
  )
)

if exist "C:\Python38\python.exe" (
  "C:\Python38\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3,8) and sys.maxsize > 2**32 else 1)" >nul 2>&1
  if not errorlevel 1 (
    "C:\Python38\python.exe" -m venv "%VENV%"
    if errorlevel 1 goto :FAILED
    goto :INSTALL_PACKAGES
  )
)

echo ERROR: Python 3.8 x64 was not found. Install Python 3.8 x64 with Tcl/Tk, then rerun this file.
goto :FAILED

:INSTALL_PACKAGES
if not exist "%VENV_PY%" goto :FAILED
"%VENV_PY%" -m ensurepip --upgrade
if errorlevel 1 goto :FAILED
"%VENV_PY%" -m pip install --upgrade pip==24.3.1 setuptools==68.2.2 wheel==0.43.0
if errorlevel 1 goto :FAILED
"%VENV_PY%" -m pip install --no-build-isolation -r "%APP_ROOT%\packaging\requirements-windows-py38.txt"
if errorlevel 1 goto :FAILED
"%VENV_PY%" -m pip check
if errorlevel 1 goto :FAILED

echo.
echo RASME_RUNTIME_SETUP=SUCCESS
echo Runtime: %VENV_PY%
echo Next: run RUN_RASME.bat
echo.
pause
endlocal & exit /b 0

:BROKEN_VENV
echo ERROR: .venv_rasme exists but its Python executable is missing.
echo It was not deleted or overwritten. Rename or inspect that folder manually, then rerun.
goto :FAILED

:FAILED
echo.
echo RASME_RUNTIME_SETUP=FAILED
echo The source and customer data have not been changed by this setup script.
pause
endlocal & exit /b 1
