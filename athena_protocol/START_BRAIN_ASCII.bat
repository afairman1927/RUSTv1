@echo off
setlocal

REM ===========================================================================
REM ATHENA BRAIN -- direct launcher for vix_mean_revert_brain.py
REM
REM Mirrors the launch pattern Tony was previously using:
REM   cd brain && python -X utf8 -u vix_mean_revert_brain.py
REM
REM Expects START_INTL_REGIME_ASCII.bat to already be running so the brain
REM can bootstrap from intl_regime_profile.json and bind the UDP listener
REM on 127.0.0.1:25010.
REM ===========================================================================

cd /d "%~dp0"
set PROJECT_ROOT=%cd%

echo.
echo ============================================================
echo  ATHENA BRAIN (vix_mean_revert_brain.py)
echo ============================================================
echo.

python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python not found. Please install Python 3.10+
    pause
    exit /b 1
)

REM Sanity: tracker's mirror file should exist before we boot the brain.
if not exist "%PROJECT_ROOT%\intl_regime_profile.json" (
    echo WARNING: intl_regime_profile.json not found at project root.
    echo The brain will run with a default UNKNOWN profile until the tracker
    echo writes the mirror file. Make sure START_INTL_REGIME_ASCII.bat is
    echo running in another window.
    echo.
)

cd /d "%PROJECT_ROOT%\brain"
echo Launching brain (Python -X utf8 -u)...
echo Look for these lines on a healthy boot:
echo   [INTL] bootstrapped from mirror: ...
echo   [INTL] listener bound to 127.0.0.1:25010
echo.
echo ============================================================
echo.

python -X utf8 -u vix_mean_revert_brain.py
set EXITCODE=%errorlevel%

echo.
echo ============================================================
echo Brain exited with code %EXITCODE%.
echo ============================================================
pause
endlocal
