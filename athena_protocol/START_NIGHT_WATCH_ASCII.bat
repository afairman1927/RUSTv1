@echo off
setlocal

REM ===========================================================================
REM ATHENA NIGHT WATCHER -- ES/MES overnight fade bot (Client ID 121)
REM
REM Trades 6:00 PM to 8:15 AM EST. Auto-flattens at 08:15 AM before the
REM 08:30 AM data drops. Sends order signals via UDP on ATHENA_UDP_PORT.
REM ===========================================================================

title ATHENA NIGHT WATCHER

cd /d "%~dp0"
set PROJECT_ROOT=%cd%

echo.
echo ============================================================
echo  ATHENA NIGHT WATCHER (night_watcher.py, Client ID 121)
echo ============================================================
echo  Trades:   ES/MES futures
echo  Hours:    18:00 - 08:15 EST
echo  Flatten:  08:15 EST (before 08:30 data)
echo ============================================================
echo.

python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python not found. Please install Python 3.10+
    pause
    exit /b 1
)

cd /d "%PROJECT_ROOT%\brain"
python -X utf8 -u night_watcher.py
set EXITCODE=%errorlevel%

echo.
echo ============================================================
echo Night Watcher exited with code %EXITCODE%.
echo ============================================================
pause
endlocal
