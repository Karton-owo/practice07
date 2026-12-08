@echo off
setlocal
set "ARGS=-NoProfile -ExecutionPolicy Bypass -File ""%~dp0install.ps1"""
if defined PRACTICE07_SILENT set "ARGS=%ARGS% -Silent"
if defined PRACTICE07_NO_LAUNCH set "ARGS=%ARGS% -NoLaunch"
if defined PRACTICE07_NO_SHORTCUTS set "ARGS=%ARGS% -NoShortcuts"
if defined PRACTICE07_INSTALL_DIR set "ARGS=%ARGS% -InstallDir ""%PRACTICE07_INSTALL_DIR%"""
powershell.exe %ARGS%
if errorlevel 1 (
    echo.
    echo Installation failed.
    pause
)
endlocal
