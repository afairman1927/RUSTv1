@echo off
title ATHENA MONITOR
cd /d "%~dp0brain"
python -X utf8 monitor.py
if errorlevel 1 (
    echo.
    echo [!] Error running monitor. Trying to install rich...
    pip install rich --quiet
    python -X utf8 monitor.py
)
pause
