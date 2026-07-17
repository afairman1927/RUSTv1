@echo off
chcp 65001 >nul 2>&1
setlocal enabledelayedexpansion

REM ============================================================================
REM BLAZE LAUNCHER
REM Boots: BLAZE Brain (Public.com) + BLAZE Health Monitor + Monitor Dashboard
REM Opens browser to http://localhost:8001
REM ============================================================================

echo.
echo ================================================================
echo.
echo      BLAZE - Brain Logic Automated Zenith Execution
echo               Public.com / Alpaca / 10 req/sec HARD
echo.
echo ================================================================
echo.

cd /d "%~dp0.."
set REPO_ROOT=%cd%

echo [1/5] Checking Python...
python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python not found. Install Python 3.10+
    pause
    exit /b 1
)
echo OK
echo.

echo [2/5] Checking Python dependencies...
python -c "import fastapi, uvicorn, alpaca, requests, dotenv" >nul 2>&1
if errorlevel 1 (
    echo Installing missing packages...
    pip install fastapi uvicorn alpaca-py requests python-dotenv
)
echo OK
echo.

echo [3/5] Starting BLAZE Brain in new window...
REM Write temp helper to avoid nested-quote issues with paths containing spaces
echo @echo off > "%TEMP%\blaze_brain.bat"
echo cd /d "%REPO_ROOT%" >> "%TEMP%\blaze_brain.bat"
echo set PYTHONIOENCODING=utf-8 >> "%TEMP%\blaze_brain.bat"
echo python -m athena_protocol.blaze.blaze_brain --strategy noop >> "%TEMP%\blaze_brain.bat"
start "BLAZE BRAIN - noop strategy" cmd /k ""%TEMP%\blaze_brain.bat""

echo Waiting 3 seconds for brain to initialize...
timeout /t 3 /nobreak >nul
echo.

echo [4/5] Starting BLAZE Health Monitor in new window...
echo @echo off > "%TEMP%\blaze_health.bat"
echo cd /d "%REPO_ROOT%" >> "%TEMP%\blaze_health.bat"
echo set PYTHONIOENCODING=utf-8 >> "%TEMP%\blaze_health.bat"
echo python -m athena_protocol.blaze.monitoring.blaze_health --cadence 10 >> "%TEMP%\blaze_health.bat"
start "BLAZE HEALTH - status daemon" cmd /k ""%TEMP%\blaze_health.bat""

timeout /t 3 /nobreak >nul
echo.

echo [5/5] Starting BLAZE Monitor Dashboard on http://localhost:8001 ...
echo @echo off > "%TEMP%\blaze_api.bat"
echo cd /d "%REPO_ROOT%" >> "%TEMP%\blaze_api.bat"
echo set PYTHONIOENCODING=utf-8 >> "%TEMP%\blaze_api.bat"
echo python -m uvicorn athena_protocol.blaze.monitoring.blaze_api:app --port 8001 >> "%TEMP%\blaze_api.bat"
start "BLAZE MONITOR - :8001" cmd /k ""%TEMP%\blaze_api.bat""

timeout /t 5 /nobreak >nul
start "" "http://localhost:8001"

echo.
echo ================================================================
echo   BLAZE STACK RUNNING
echo.
echo   Brain:      python -m athena_protocol.blaze.blaze_brain
echo   Monitor:    python -m athena_protocol.blaze.monitoring.blaze_health
echo   Dashboard:  http://localhost:8001
echo.
echo   Files:
echo     blaze_heartbeat.json           (brain writes)
echo     blaze_status.json              (monitor writes, dashboard reads)
echo     blaze_trades.json              (trade journal)
echo     blaze_rate_override_audit.jsonl (GME override audit log)
echo.
echo   Close the three server windows when done.
echo ================================================================
echo.
pause
endlocal
