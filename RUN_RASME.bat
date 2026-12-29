@echo off
setlocal EnableExtensions DisableDelayedExpansion
for %%I in ("%~dp0.") do set "APP_ROOT=%%~fI"
cd /d "%APP_ROOT%" || goto :BAD_ROOT

if not exist "%APP_ROOT%\run_rasme.py" goto :BAD_ROOT
set "MESSAGE_POLICY=%APP_ROOT%\src\rasme_kasebi_persian\ui\global_messagebox_policy.py"
if not exist "%MESSAGE_POLICY%" goto :MESSAGE_POLICY_MISSING
findstr /c:Stage560 "%MESSAGE_POLICY%" >nul
if errorlevel 1 goto :MESSAGE_POLICY_MISSING

set "WASTE_SERVICE=%APP_ROOT%\src\rasme_shared_core\inventory.py"
set "WASTE_UI=%APP_ROOT%\src\rasme_kasebi_persian\ui\inventory_screen.py"
if not exist "%WASTE_SERVICE%" goto :WASTE_SERVICE_MISSING
if not exist "%WASTE_UI%" goto :WASTE_UI_MISSING
findstr /c:STAGE564_WASTE_HISTORY_NET_RECONCILIATION "%WASTE_SERVICE%" >nul
if errorlevel 1 goto :WASTE_SERVICE_MISSING
findstr /c:STAGE564_WASTE_HISTORY_NET_RECONCILIATION "%WASTE_UI%" >nul
if errorlevel 1 goto :WASTE_UI_MISSING

rem Reuse the already validated application runtime first when present.
set "PYTHON_EXE="
if exist "%APP_ROOT%\.venv_stage518_transfer\Scripts\python.exe" set "PYTHON_EXE=%APP_ROOT%\.venv_stage518_transfer\Scripts\python.exe"
rem Otherwise use the clean archive runtime created by INSTALL_RASME_RUNTIME.bat.
if not defined PYTHON_EXE if exist "%APP_ROOT%\.venv_rasme\Scripts\python.exe" set "PYTHON_EXE=%APP_ROOT%\.venv_rasme\Scripts\python.exe"
if not defined PYTHON_EXE if defined LOCALAPPDATA if exist "%LOCALAPPDATA%\Programs\Python\Python38\python.exe" set "PYTHON_EXE=%LOCALAPPDATA%\Programs\Python\Python38\python.exe"
if not defined PYTHON_EXE if exist "C:\Python38\python.exe" set "PYTHON_EXE=C:\Python38\python.exe"

if defined PYTHON_EXE goto :RUN_EXE

where py.exe >nul 2>&1
if not errorlevel 1 goto :RUN_PY_LAUNCHER
where python.exe >nul 2>&1
if not errorlevel 1 goto :RUN_PYTHON_COMMAND
goto :RUNTIME_MISSING

:RUN_EXE
"%PYTHON_EXE%" -c "import sys,tkinter,reportlab,arabic_reshaper,bidi,PIL,pypdf,PyPDF2,certifi,cryptography; raise SystemExit(0 if sys.version_info[:2] == (3,8) and sys.maxsize > 2**32 else 1)" >nul 2>&1
if errorlevel 1 goto :RUNTIME_INCOMPLETE
goto :START_EXE

:RUN_PY_LAUNCHER
py -3.8 -c "import sys,tkinter,reportlab,arabic_reshaper,bidi,PIL,pypdf,PyPDF2,certifi,cryptography; raise SystemExit(0 if sys.version_info[:2] == (3,8) and sys.maxsize > 2**32 else 1)" >nul 2>&1
if errorlevel 1 goto :RUNTIME_INCOMPLETE
set "PYTHONPATH=%APP_ROOT%\src;%PYTHONPATH%"
echo ============================================================
echo RASME KASEBI - MAIN APPLICATION LAUNCHER
echo Source root: %APP_ROOT%
echo Message renderer: Stage560
echo Waste inventory module: Stage564
echo Starting run_rasme.py directly. No Stage518/519 repair is run.
echo Runtime: Python 3.8 x64
echo ============================================================
py -3.8 "%APP_ROOT%\run_rasme.py" %*
goto :CHECK_EXIT

:RUN_PYTHON_COMMAND
python -c "import sys,tkinter,reportlab,arabic_reshaper,bidi,PIL,pypdf,PyPDF2,certifi,cryptography; raise SystemExit(0 if sys.version_info[:2] == (3,8) and sys.maxsize > 2**32 else 1)" >nul 2>&1
if errorlevel 1 goto :RUNTIME_INCOMPLETE
set "PYTHONPATH=%APP_ROOT%\src;%PYTHONPATH%"
echo ============================================================
echo RASME KASEBI - MAIN APPLICATION LAUNCHER
echo Source root: %APP_ROOT%
echo Message renderer: Stage560
echo Waste inventory module: Stage564
echo Starting run_rasme.py directly. No Stage518/519 repair is run.
echo Runtime: Python 3.8 x64
echo ============================================================
python "%APP_ROOT%\run_rasme.py" %*
goto :CHECK_EXIT

:START_EXE
set "PYTHONPATH=%APP_ROOT%\src;%PYTHONPATH%"
echo ============================================================
echo RASME KASEBI - MAIN APPLICATION LAUNCHER
echo Source: %APP_ROOT%
echo Message renderer: Stage560
echo Waste inventory module: Stage564
echo Starting run_rasme.py directly. No Stage518/519 repair is run.
echo Runtime: %PYTHON_EXE%
echo Requirements profile: packaging\requirements-windows-py38.txt
echo ============================================================
"%PYTHON_EXE%" "%APP_ROOT%\run_rasme.py" %*

:CHECK_EXIT
set "APP_EXIT=%ERRORLEVEL%"
if not "%APP_EXIT%"=="0" (
  echo.
  echo Rasme Kasebi exited with code %APP_EXIT%.
  pause
)
endlocal & exit /b %APP_EXIT%

:WASTE_SERVICE_MISSING
 echo ERROR: Stage564 waste-inventory service was not found in this source directory.
 echo Apply the Stage564 waste-flow patch to this project root before starting.
 goto :START_ERROR

:WASTE_UI_MISSING
 echo ERROR: Stage564 waste-inventory UI was not found in this source directory.
 echo Apply the Stage564 waste-flow patch to this project root before starting.
 goto :START_ERROR

:MESSAGE_POLICY_MISSING
echo ERROR: Stage560 message renderer was not found in this source directory.
echo Extract the complete Stage560 patch into this exact project root and try again.
goto :START_ERROR

:RUNTIME_MISSING
echo ERROR: Python 3.8 x64 was not found.
echo Run INSTALL_RASME_RUNTIME.bat once, then start RUN_RASME.bat again.
goto :START_ERROR

:RUNTIME_INCOMPLETE
echo ERROR: Python 3.8 x64 was found, but one or more application packages are missing.
echo Required packages are listed in packaging\requirements-windows-py38.txt.
echo Run INSTALL_RASME_RUNTIME.bat once, then start RUN_RASME.bat again.
goto :START_ERROR

:BAD_ROOT
echo ERROR: run_rasme.py was not found in the application source root.
goto :START_ERROR

:START_ERROR
echo.
echo The application was not started. No license, database, device key, token, or transfer lock was changed by this launcher.
pause
endlocal & exit /b 1
