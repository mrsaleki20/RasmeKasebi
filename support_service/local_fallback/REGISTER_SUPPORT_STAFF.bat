@echo off
setlocal
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
if not exist "register_support_staff.py" goto missing
py -3.8 --version >nul 2>nul
if not errorlevel 1 goto use_py38
py -3 --version >nul 2>nul
if not errorlevel 1 goto use_py3
python --version >nul 2>nul
if not errorlevel 1 goto use_python
echo Python 3.8 or newer was not found.
goto finish
:use_py38
py -3.8 -X utf8 "register_support_staff.py"
goto finish
:use_py3
py -3 -X utf8 "register_support_staff.py"
goto finish
:use_python
python -X utf8 "register_support_staff.py"
goto finish
:missing
echo Staff registration file is missing. Extract the complete ZIP first.
:finish
echo.
pause
endlocal
