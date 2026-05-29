@echo off
title Athena Launcher
echo Starting Athena Protocol...
echo.

set BRAIN_DIR=%~dp0athena_protocol\brain
set ROOT_DIR=%~dp0

:: Terminal 1 - VIX Mean Reversion Brain (intraday, clientId 128)
start "ATHENA VIX BRAIN" cmd /k "cd /d "%BRAIN_DIR%" && python -X utf8 -u vix_mean_revert_brain.py >> brain.log 2>&1"

:: Small delay so IB connections dont clash
timeout /t 3 /nobreak >nul

:: Terminal 2 - Synthetic VIX GPU Engine (clientId 125)
start "SYNTHETIC VIX ENGINE" cmd /k "cd /d "%BRAIN_DIR%" && python synthetic_vix_engine.py"

timeout /t 3 /nobreak >nul

:: Terminal 3 - Overnight Gap Brain (clientId 129)
::   Runs 3:30 PM - 10:00 AM ET. Safe to leave running 24/7.
start "ATHENA GAP BRAIN" cmd /k "cd /d "%BRAIN_DIR%" && python vix_overnight_gap.py"

echo.
echo All three processes launched:
echo   [128] ATHENA VIX BRAIN     - intraday mean reversion
echo   [125] SYNTHETIC VIX ENGINE - GPU vol surface
echo   [129] ATHENA GAP BRAIN     - overnight 9:30 open gap
echo.
echo You can close this window.
timeout /t 5 /nobreak >nul
