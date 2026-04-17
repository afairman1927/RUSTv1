@echo off
setlocal

timeout /t 2 /nobreak >nul

taskkill /FI "WINDOWTITLE eq Athena Paper Sniper" /FI "IMAGENAME eq cmd.exe" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq Athena Dashboard Server" /FI "IMAGENAME eq cmd.exe" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq Athena Brain (Python + Polars)" /FI "IMAGENAME eq cmd.exe" /T /F >nul 2>&1

endlocal
