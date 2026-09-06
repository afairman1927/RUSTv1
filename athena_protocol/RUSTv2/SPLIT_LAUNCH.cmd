@echo off
REM ─────────────────────────────────────────────────────────────────
REM  Athena + Hermes split terminal launcher
REM  Left pane  : Athena Live API  (http://localhost:8001)
REM  Right pane : Hermes gateway log tail
REM  Opens ATHENA_COMMAND.html in the default browser after 3s.
REM ─────────────────────────────────────────────────────────────────

set ROOT=%~dp0
set VENV=%ROOT%.venv312\Scripts\python.exe
set API_SCRIPT=%ROOT%api\live_api.py
set HERMES_LOG=%LOCALAPPDATA%\hermes\gateway-starts.log
set DASHBOARD=%ROOT%ATHENA_COMMAND.html

REM Launch Windows Terminal with split panes
wt --title "Athena Command" ^
  new-tab --title "Athena API" --startingDirectory "%ROOT%" -- cmd /k "%VENV%" -m uvicorn api.live_api:app --port 8001 --host 0.0.0.0 ^
  ; split-pane --title "Hermes Gateway" --startingDirectory "%LOCALAPPDATA%\hermes" -- cmd /k powershell -NoExit -Command "Get-Content gateway-starts.log -Wait -Tail 40"

REM Open dashboard in browser after a short delay
timeout /t 3 /nobreak >nul
start "" "http://localhost:8001/ui/ATHENA_COMMAND.html"
