@echo off
setlocal

REM ===========================================================================
REM ATHENA WATCHDOG -- process death-notify (Telegram)
REM
REM Monitors expected brain processes once per minute. Alerts on death (after
REM ~3 min confirmation), on recovery, and once per day at 08:00 ET as a
REM positive heartbeat. Standalone -- imports nothing from brain modules.
REM
REM Single-instance: lockfile at _watchdog.pid prevents double-launch.
REM ===========================================================================

title ATHENA WATCHDOG

cd /d "%~dp0"
set PROJECT_ROOT=%cd%

echo.
echo ============================================================
echo  ATHENA WATCHDOG (brain\watchdog.py)
echo ============================================================
echo  Monitors:  intl_regime_tracker, vix_brain, night_watcher, athena_api
echo  Telegram:  TG_BOT_TOKEN / TG_CHAT_ID from ..\.env
echo  Heartbeat: 08:00 ET daily
echo ============================================================
echo.

python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python not found. Please install Python 3.10+
    pause
    exit /b 1
)

pip show psutil >nul 2>&1
if errorlevel 1 (
    echo Installing psutil ...
    pip install psutil
)

cd /d "%PROJECT_ROOT%\brain"
python -X utf8 -u watchdog.py
set EXITCODE=%errorlevel%

echo.
echo ============================================================
echo Watchdog exited with code %EXITCODE%.
echo ============================================================
pause
endlocal
