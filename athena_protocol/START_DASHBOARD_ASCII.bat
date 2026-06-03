@echo off
setlocal

REM ===========================================================================
REM ATHENA LIVE DASHBOARD -- single-screen CLI observer
REM
REM Refresh cadence mirrors brain._vix_options_open():
REM   ACTIVE window (weekday 03:00-09:15 ET or 09:30-16:15 ET) -> 30s
REM   IDLE                                                       -> 3min
REM
REM Pure read-only. Imports nothing from brain/tracker/sniper.
REM ===========================================================================

REM Force UTF-8 codepage for color + unicode
chcp 65001 >nul 2>&1

title ATHENA LIVE DASHBOARD

cd /d "%~dp0"
set PROJECT_ROOT=%cd%

echo.
echo ============================================================
echo  ATHENA LIVE DASHBOARD (brain\dashboard.py)
echo ============================================================
echo  Reads:   intl_regime_profile.json
echo           _vix_brain.log
echo           _watchdog_state.json
echo           live process snapshot (psutil)
echo  Cadence: 30s active window / 3min idle
echo  Exit:    Ctrl+C
echo ============================================================
echo.

python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python not found. Please install Python 3.10+
    pause
    exit /b 1
)

pip show colorama >nul 2>&1
if errorlevel 1 (
    echo Installing colorama ...
    pip install colorama
)

pip show psutil >nul 2>&1
if errorlevel 1 (
    echo Installing psutil ...
    pip install psutil
)

python -X utf8 -u "%PROJECT_ROOT%\brain\dashboard.py"
set EXITCODE=%errorlevel%

echo.
echo ============================================================
echo Dashboard exited with code %EXITCODE%.
echo ============================================================
pause
endlocal
