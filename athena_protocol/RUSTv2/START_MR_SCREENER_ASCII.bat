@echo off
setlocal

REM ===========================================================================
REM ATHENA MEAN-REVERSION SCREENER (ASCII-safe wrapper)
REM
REM READ-ONLY: no IB connection, no orders, no UDP to the sniper.
REM Ranks sector ETFs + mid-caps by reversion frequency NET of costs and
REM watches for live STRETCHED -> TRIGGER transitions during the session.
REM
REM Journals (additive, on top of existing journaling):
REM   mean_reversion_journal.jsonl    one line per scan
REM   mean_reversion_triggers.jsonl   one line per live transition
REM   reports\SCREENER\...            dated full snapshots
REM ===========================================================================

cd /d "%~dp0"
set PROJECT_ROOT=%cd%

echo.
echo ============================================================
echo  ATHENA MEAN-REVERSION SCREENER  (read-only, no IB needed)
echo ============================================================
echo.

python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python not found. Please install Python 3.10+
if not "%1"=="--scheduled" pause
    exit /b 1
)

echo Running offline self-test (no network needed)...
echo.
cd /d "%PROJECT_ROOT%\brain"
python mean_reversion_screener.py --self-test
if errorlevel 1 (
    echo.
    echo SELF-TEST FAILED -- aborting.
if not "%1"=="--scheduled" pause
    exit /b 1
)

echo.
echo Self-test passed. Starting watch mode (5-min polls)...
echo.
echo   Data source:   Yahoo chart endpoint (free, no key, no IB)
echo   Journal:       %PROJECT_ROOT%\mean_reversion_journal.jsonl
echo   Triggers:      %PROJECT_ROOT%\mean_reversion_triggers.jsonl
echo   Reports:       %PROJECT_ROOT%\reports\SCREENER\
echo.
echo   Close this window to stop the screener.
echo ============================================================
echo.

python mean_reversion_screener.py --watch
set EXITCODE=%errorlevel%

echo.
echo ============================================================
echo Screener exited with code %EXITCODE%.
echo ============================================================
if not "%1"=="--scheduled" pause
endlocal
