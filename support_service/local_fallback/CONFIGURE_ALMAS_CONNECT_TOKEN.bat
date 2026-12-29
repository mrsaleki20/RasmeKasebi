@echo off
setlocal
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
if not exist "configure_almas_connect_bale_token.py" goto missing
py -3.8 --version >nul 2>nul
if not errorlevel 1 goto use_py38
py -3 --version >nul 2>nul
if not errorlevel 1 goto use_py3
python --version >nul 2>nul
if not errorlevel 1 goto use_python
echo Python 3.8 or newer was not found. Install Python with Tcl/Tk.
goto finish
:use_py38
py -3.8 -X utf8 "configure_almas_connect_bale_token.py"
goto finish
:use_py3
py -3 -X utf8 "configure_almas_connect_bale_token.py"
goto finish
:use_python
python -X utf8 "configure_almas_connect_bale_token.py"
goto finish
:missing
echo Token configuration file is missing. Extract the complete ZIP first.
:finish
echo.
pause
endlocal
