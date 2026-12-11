@echo off
setlocal
cd /d "%~dp0"

rem Use the system Python 3.12 interpreter (no virtualenv)
py -3.12 -c "import sys" >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python 3.12 not found. Install Python 3.12 and ensure the py launcher is in PATH.
    exit /b 1
)

py -3.12 -m javsp %*
endlocal
