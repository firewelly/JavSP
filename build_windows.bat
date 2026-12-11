@echo off
setlocal
cd /d "%~dp0"

rem Build JavSP.exe (onedir) with system Python 3.12, then place
rem config.yml / data / image next to the exe so resource_path can find them.
py -3.12 -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
    echo [ERROR] PyInstaller not found. Install it first:
    echo   py -3.12 -m pip install pyinstaller -i https://pypi.tuna.tsinghua.edu.cn/simple
    exit /b 1
)

py -3.12 -m PyInstaller --noconfirm --clean JavSP.spec
if errorlevel 1 exit /b 1

copy /y config.yml dist\JavSP\config.yml >nul
xcopy /e /i /y data dist\JavSP\data >nul
xcopy /e /i /y image dist\JavSP\image >nul

echo.
echo Done. Package: dist\JavSP\JavSP.exe
endlocal
