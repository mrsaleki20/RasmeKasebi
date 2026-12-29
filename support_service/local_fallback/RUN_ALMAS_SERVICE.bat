@echo off
setlocal
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
if not exist "run_almas_service.py" goto missing
if not exist "src\almas_service\bot_runtime.py" goto incomplete
py -3.8 --version >nul 2>nul
if not errorlevel 1 goto use_py38
py -3 --version >nul 2>nul
if not errorlevel 1 goto use_py3
python --version >nul 2>nul
if not errorlevel 1 goto use_python
echo Python 3.8 or newer was not found.
goto finish
:use_py38
echo Starting ALMAS Service with Python 3.8...
py -3.8 -X utf8 -u "run_almas_service.py"
goto finish
:use_py3
echo Starting ALMAS Service with Python 3...
py -3 -X utf8 -u "run_almas_service.py"
goto finish
:use_python
echo Starting ALMAS Service with Python...
python -X utf8 -u "run_almas_service.py"
goto finish
:missing
echo run_almas_service.py is missing. Extract the complete ZIP first.
goto finish
:incomplete
echo Program files are incomplete. Extract the ZIP again to a new folder.
:finish
echo.
echo Service process finished. Keep the output for troubleshooting.
echo Do not share your token or credentials file.
pause
endlocal
