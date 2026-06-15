@echo off
REM ============================================================
REM  LAUNCH_ATHENA.bat   (one-click full startup)
REM  Prompts for paper or live, kills zombies, dismisses any
REM  hidden Gateway disclaimer dialog, launches the brain in
REM  the background, then opens the color-coded TUI dashboard.
REM ============================================================
setlocal enabledelayedexpansion
title Athena - Launcher
cd /d "%~dp0"

cls
echo.
echo  ============================================================
echo                  ATHENA VIX BRAIN - LAUNCHER
echo  ============================================================
echo.
echo    [1]  PAPER TRADING   ^(port 4002, simulated^)
echo    [2]  LIVE  TRADING   ^(port 4001, REAL MONEY^)
echo    [Q]  Quit
echo.
set MODE=
set /p MODE=  Choose [1/2/Q]:
if /I "%MODE%"=="Q" goto :end
if "%MODE%"=="" set MODE=1

set IB_PORT_TARGET=4002
set MODE_LABEL=PAPER
if "%MODE%"=="2" (
    set IB_PORT_TARGET=4001
    set MODE_LABEL=LIVE
    echo.
    echo  *** WARNING: LIVE TRADING MODE - REAL MONEY ***
    echo.
    set CONFIRM=
    set /p CONFIRM=  Type YES to confirm:
    if /I not "!CONFIRM!"=="YES" (
        echo  Cancelled.
        goto :end
    )
)

echo.
echo  Mode: %MODE_LABEL%  ^(port %IB_PORT_TARGET%^)
echo.

REM ---- 1. Kill any leftover brain python ---------------------
echo  [1/5] Stopping any prior brain instances...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'vix_mean_revert_brain' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
timeout /t 1 /nobreak >nul

REM ---- 2. Patch .env to the selected port --------------------
echo  [2/5] Setting IB_PORT=%IB_PORT_TARGET% in .env...
powershell -NoProfile -Command "$txt = Get-Content '.env' -Raw; $txt = [regex]::Replace($txt, '(?m)^IB_PORT\s*=.*$', 'IB_PORT=%IB_PORT_TARGET%                  # set by LAUNCH_ATHENA.bat ' + (Get-Date -Format 's')); Set-Content '.env' -Value $txt -NoNewline"

REM ---- 3. Probe Gateway port (IBC handles disclaimer) -------
echo  [3/5] Probing IB Gateway on port %IB_PORT_TARGET%...
powershell -NoProfile -Command "$port=%IB_PORT_TARGET%; $r=Test-NetConnection -ComputerName 127.0.0.1 -Port $port -WarningAction SilentlyContinue -InformationLevel Quiet; if (-not $r) { Write-Host ('       [ERROR] IB Gateway NOT listening on port ' + $port + '.') -ForegroundColor Red; Write-Host '       IBC may have failed or Gateway crashed. Tail of latest IBC log:' -ForegroundColor Red; $log = Get-ChildItem 'C:\IBC\Logs\IBC-*GATEWAY*.txt' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1; if ($log) { Write-Host ('       --- ' + $log.FullName + ' ---') -ForegroundColor Yellow; Get-Content $log.FullName -Tail 30 | ForEach-Object { Write-Host ('       ' + $_) } } else { Write-Host '       (no IBC log found at C:\IBC\Logs)' -ForegroundColor Yellow }; exit 1 }; Write-Host ('       [OK] IB Gateway listening on 4002.') -ForegroundColor Green"
if errorlevel 1 (
    echo.
    echo  Aborting - IB Gateway not reachable. Check IBC log above or restart via C:\IBC\athena_gateway_cycle.bat
    pause
    goto :end
)

REM Informational: tail the most recent IBC log so any warnings surface
powershell -NoProfile -Command "$log = Get-ChildItem 'C:\IBC\Logs\IBC-*GATEWAY*.txt' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1; if ($log) { Write-Host ('       IBC log tail (' + $log.Name + '):') -ForegroundColor DarkGray; Get-Content $log.FullName -Tail 8 | ForEach-Object { Write-Host ('         ' + $_) -ForegroundColor DarkGray } }"

REM ---- 4. Launch the brain TRULY HIDDEN (no console window) --
REM     pythonw.exe is the GUI-subsystem Python launcher - it spawns no
REM     console at all. The brain still writes to _vix_brain.log so the
REM     dashboard can read its state. No more blank black window leftover.
echo  [4/5] Launching patched brain ^(hidden background process^)...
powershell -NoProfile -Command "Start-Process -FilePath 'pythonw' -ArgumentList '-X','utf8','brain\vix_mean_revert_brain.py' -WorkingDirectory '%~dp0' -WindowStyle Hidden -RedirectStandardOutput '_vix_brain.log' -RedirectStandardError '_vix_brain.err'"
timeout /t 4 /nobreak >nul

REM Quick sanity check that brain stayed alive
powershell -NoProfile -Command "$b = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'vix_mean_revert_brain' }; if ($b) { Write-Host '       Brain alive PID '$b.ProcessId -ForegroundColor Green } else { Write-Host '       WARNING: Brain not running yet - check _vix_brain.log if it does not appear in dashboard within 30s' -ForegroundColor Yellow }"

REM ---- 5. Open the TUI dashboard in THIS window --------------
echo  [5/5] Opening dashboard. Press Ctrl-C in this window to quit dashboard.
echo        (Brain keeps running in background even after you close this window.)
echo        (To stop the brain entirely, run KILL_ALL_ATHENA.bat.)
timeout /t 2 /nobreak >nul
python -X utf8 -u brain_dashboard.py

REM After dashboard exits (Ctrl-C), exit launcher cleanly without "press any key"
echo.
echo  ============================================================
echo   Dashboard closed. Brain is still running in the background.
echo   - Reopen dashboard alone:  START_DASHBOARD_TUI.bat
echo   - Stop the brain entirely: KILL_ALL_ATHENA.bat
echo  ============================================================
goto :final_end

:end
echo.
echo  Launcher cancelled.
pause

:final_end
endlocal
