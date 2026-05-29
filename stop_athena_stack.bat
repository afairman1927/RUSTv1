@echo off
echo ================================================
echo  ATHENA STACK — Shutting down...
echo ================================================

:: ── Kill by window title ──────────────────────────
taskkill /FI "WINDOWTITLE eq Athena Dashboard Server" /FI "IMAGENAME eq cmd.exe" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq Athena IB Brain"          /FI "IMAGENAME eq cmd.exe" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq Cookie Monster Brain"     /FI "IMAGENAME eq cmd.exe" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq VIX Brain"                /FI "IMAGENAME eq cmd.exe" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq Synthetic VIX Engine"     /FI "IMAGENAME eq cmd.exe" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq Portfolio Janitor"        /FI "IMAGENAME eq cmd.exe" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq Darkpool Telemetry"       /FI "IMAGENAME eq cmd.exe" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq Night Watch Brain"        /FI "IMAGENAME eq cmd.exe" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq Athena UI"                /FI "IMAGENAME eq cmd.exe" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq Athena Rust Engine"       /FI "IMAGENAME eq cmd.exe" /T /F >nul 2>&1

:: ── Kill any node process on port 3000 (the real fix) ──
echo Freeing port 3000...
for /f "tokens=5" %%a in ('netstat -aon ^| findstr /R ":3000 "') do (
    taskkill /F /PID %%a >nul 2>&1
)

:: ── Kill any node process on port 5173 (Vite HMR) ──
echo Freeing port 5173...
for /f "tokens=5" %%a in ('netstat -aon ^| findstr /R ":5173 "') do (
    taskkill /F /PID %%a >nul 2>&1
)

:: ── Kill Python brains directly ───────────────────
taskkill /IM python.exe /F >nul 2>&1

:: ── Kill any Tauri/Rust process ───────────────────
taskkill /IM athena.exe /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq Athena Command Center" /T /F >nul 2>&1

timeout /t 2 /nobreak >nul
echo All processes stopped. Ports 3000 and 5173 freed.
