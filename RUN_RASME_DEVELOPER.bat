@echo off
setlocal EnableExtensions DisableDelayedExpansion
for %%I in ("%~dp0.") do set "APP_ROOT=%%~fI"
if not exist "%APP_ROOT%\run_rasme.py" goto :BAD_ROOT

rem Full product entitlement access is restricted to this isolated developer profile.
rem No customer LOCALAPPDATA database is read or changed by this launcher.
set "RASME_KASEBI_DATA_DIR=%APP_ROOT%\DEV_TEST_DATA_STAGE395"
set "RASME_DEVELOPMENT_UI_PREVIEW_ALL_MODULES=1"
set "RASME_DEVELOPMENT_BALE_LIVE_TEST=0"

if not exist "%RASME_KASEBI_DATA_DIR%" mkdir "%RASME_KASEBI_DATA_DIR%" >nul 2>&1
if not exist "%RASME_KASEBI_DATA_DIR%" goto :DATA_ERROR

echo ============================================================
echo RASME KASEBI - FULL ACCESS DEVELOPER MODE
echo License key: NOT REQUIRED in this isolated development profile
echo Data profile: %RASME_KASEBI_DATA_DIR%
echo Live external messaging: DISABLED by default
echo ============================================================
echo This mode uses a separate test database. Do not copy live customer data here.
echo For real Bale/API testing, configure test credentials and use an explicit
 echo live-test procedure. The development unlock does not bypass provider security.
echo.
call "%APP_ROOT%\RUN_RASME.bat" %*
set "APP_EXIT=%ERRORLEVEL%"
endlocal & exit /b %APP_EXIT%

:BAD_ROOT
echo ERROR: run_rasme.py was not found in the application source root.
goto :START_ERROR

:DATA_ERROR
echo ERROR: isolated developer data directory could not be created.
goto :START_ERROR

:START_ERROR
echo.
pause
endlocal & exit /b 1
