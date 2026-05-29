@echo off
REM ════════════════════════════════════════════════════════════════════════════════
REM ATHENA SNIPER - Build & Run Script (Resilient Version)
REM ════════════════════════════════════════════════════════════════════════════════

setlocal enabledelayedexpansion

echo.
echo ╔════════════════════════════════════════════════════════════════╗
echo ║  ATHENA SNIPER - RESILIENT BUILD & RUN                        ║
echo ╚════════════════════════════════════════════════════════════════╝
echo.

REM Kill any existing sniper processes
echo [1/4] Stopping any running sniper processes...
taskkill /F /IM sniper.exe 2>nul
taskkill /F /IM athena_sniper.exe 2>nul
timeout /t 2 /nobreak

REM Build release version
echo.
echo [2/4] Building release binary with cargo...
cd /d "%~dp0"
cargo build --release
if errorlevel 1 (
    echo.
    echo ERROR: Cargo build failed!
    pause
    exit /b 1
)

echo.
echo [3/4] Build successful! Binary ready at: target\release\sniper.exe
timeout /t 2 /nobreak

REM Run the sniper
echo.
echo [4/4] Starting ATHENA SNIPER (resilient version)...
echo ════════════════════════════════════════════════════════════════
echo.
target\release\sniper.exe

REM If it exits, show message
echo.
echo ════════════════════════════════════════════════════════════════
echo Sniper has stopped. Press any key to close this window.
pause >nul
