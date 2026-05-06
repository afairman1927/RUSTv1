@echo off
title Athena Global Execution Stack
cd /d "%~dp0"

echo =====================================================
echo   ATHENA TRADING STACK — GLOBAL EXECUTION
echo   IB Gateway must already be running on port 4002
echo =====================================================
echo.

:: ── 0. Nuke anything still holding ports ──────────
echo Clearing port 3000 and 5007...
for /f "tokens=5" %%a in ('netstat -aon ^| findstr /R ":3000 " 2^>nul') do (
    taskkill /F /PID %%a >nul 2>&1
)
for /f "tokens=5" %%a in ('netstat -aon ^| findstr /R ":5007 " 2^>nul') do (
    taskkill /F /PID %%a >nul 2>&1
)
timeout /t 2 /nobreak > nul

:: ── 1. VIX Mean Reversion Brain (PRIMARY) ───────────────────────
::    Trades VIX index options on mean reversion setups. clientId=127.
echo Starting VIX Mean Reversion Brain...
start "VIX Brain" /MIN cmd /k "title VIX Brain && python -u athena_protocol\brain\vix_mean_revert_brain.py"
timeout /t 2 /nobreak > nul

:: ── 1b. Sector Breath Trader (SECONDARY) ────────────────────────
::    Trades options on rotational sector ETFs. clientId=126.
::    Both brains push UDP signals to port 5007; executor differentiates
::    by contract symbol.
echo Starting Sector Breath Trader (parallel)...
start "Sector Brain" /MIN cmd /k "title Sector Brain && python -u athena_protocol\brain\sector_breath_trader.py"
timeout /t 3 /nobreak > nul

:: ── 2. Desktop Tauri GUI & Rust Execution Core ─────────
echo Starting Rust Execution Engine ^& UI...
start "Athena Rust Engine" /MIN cmd /k "title Athena Rust Frame && npm run tauri:dev"


echo.
echo =====================================================
echo   Stack is completely live.
echo   - VIX Brain (PRIMARY) watching VIX/VVIX/VX-front-month for mean-reversion setups
echo   - Sector Brain (SECONDARY) scanning compliant ETFs for rotational moves
echo   - War Room UI and Node API are managed by Tauri
echo   - Ladder-up on winners with 5min cooldown
echo.
echo   Closing this window will NOT stop the stack.
echo   Use the Stop icon inside the app to terminate.
echo =====================================================
exit
