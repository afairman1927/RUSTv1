@echo off
chcp 65001 >nul 2>&1
setlocal

REM ============================================================================
REM ATHENA INTERNATIONAL MARKETS REGIME TRACKER
REM
REM Background daemon that watches global cross-asset tape (EFA / EEM /
REM regional ETFs / FX / TLT / HYG / EMB / GLD / USO / CPER) and broadcasts a
REM TradingProfile to the active brain over UDP 25010 (and mirrors to
REM intl_regime_profile.json).
REM
REM Run this *alongside* START_ATHENA.bat — same IB Gateway, separate
REM clientId (142).  Close this window to stop the tracker; the brain will
REM keep its last-known profile and continue running.
REM ============================================================================

cd /d "%~dp0"
set PROJECT_ROOT=%cd%

echo.
echo ================================================================
echo.
echo      ATHENA INTERNATIONAL MARKETS REGIME TRACKER
echo.
echo ================================================================
echo.

REM ── Python check ────────────────────────────────────────────────────────────
python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python not found.  Please install Python 3.10+
    pause
    exit /b 1
)

REM ── Ensure ib_insync is installed (the daemon uses the same client lib) ────
pip show ib_insync >nul 2>&1
if errorlevel 1 (
    echo Installing ib_insync ...
    pip install ib_insync
)

REM ── Sanity-check the classifier against the synthetic scenarios first ──────
echo Running classifier self-test (no IB needed)...
echo.
cd /d "%PROJECT_ROOT%\brain"
python international_regime_tracker.py --self-test
if errorlevel 1 (
    echo.
    echo SELF-TEST FAILED — aborting before connecting to IB.
    pause
    exit /b 1
)

echo.
echo Self-test passed.  Starting live tracker against IB Gateway...
echo.
echo   IB Gateway:    %IB_HOST%:%IB_PORT%    (defaults 127.0.0.1:4002)
echo   Client ID:     %INTL_TRACKER_CLIENT_ID%  (default 142)
echo   UDP target:    %ATHENA_INTL_UDP_HOST%:%ATHENA_INTL_UDP_PORT%  (default 127.0.0.1:25010)
echo   Mirror file:   %PROJECT_ROOT%\intl_regime_profile.json
echo.
echo   Close this window to stop the tracker.
echo ================================================================
echo.

REM Run the daemon in the foreground so this console window IS the tracker.
python international_regime_tracker.py
set EXITCODE=%errorlevel%

echo.
echo ================================================================
echo Tracker exited with code %EXITCODE%.
echo ================================================================
pause
endlocal
