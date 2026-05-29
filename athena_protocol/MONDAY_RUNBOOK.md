# ATHENA Monday-Morning Runbook

Single-page checklist for bringing the stack up clean. Read top to bottom.

## 1. Pre-flight (before 9:00 ET)

| Check | Command / Action | Healthy looks like |
|---|---|---|
| IB Gateway up | look at Gateway window in taskbar | green "Connected", port 4002 listening |
| `.env` present | `Test-Path "C:\Users\afair\THE PUB\RUSTv1\.env"` | `True` |
| Git clean | `cd athena_protocol; git status` | `nothing to commit, working tree clean` |
| No stale processes | `Get-CimInstance Win32_Process \| Where-Object { $_.CommandLine -like "*vix_mean_revert_brain*" -or $_.CommandLine -like "*night_watcher*" }` | empty unless you meant to leave them running over the weekend |

## 2. Start order

Start in this exact sequence. Each launcher opens its own window; leave them open.

1. **Intl regime tracker** — `START_INTL_REGIME_ASCII.bat`
   Healthy boot lines:
   ```
   [INTL] Self-test passed
   [INTL] Connected to IB Gateway 127.0.0.1:4002 (clientId=142)
   [INTL] listening on UDP 127.0.0.1:25010 ... or writing intl_regime_profile.json
   ```
   Wait until you see `intl_regime_profile.json` appear / get updated at the project root.

2. **VIX brain** — `START_BRAIN_ASCII.bat`
   Healthy boot lines:
   ```
   [INTL] bootstrapped from mirror: <REGIME_NAME> (seq=N)
   [BRAIN] Connected to IB Gateway 127.0.0.1:4002 (clientId=128)
   [BRAIN] Subscribed: VIX (spot)
   [BRAIN] Subscribed: VVIX
   [BRAIN] Subscribed: SPY (context)
   ```
   The `Error 200 ... VX, exchange='CFE'` warning is expected fallback (uses spot VIX instead of VX futures).

3. **Night watcher** — `START_NIGHT_WATCH_ASCII.bat` (only if you want ES/MES overnight fades)
   Healthy boot lines:
   ```
   [NIGHT WATCH] Dialing IB Gateway on 127.0.0.1:4002 (Client 121)...
   [NIGHT WATCH] Online. The Night is Dark and Full of Terrors.
   ```

4. **Watchdog** — `START_WATCHDOG_ASCII.bat` (start last)
   Healthy boot: console prints `[WATCHDOG] Online. Monitoring 4 processes`. Lockfile `_watchdog.pid` appears at the project root.

5. **API + dashboard** (optional) — `START_ATHENA.bat`. Opens FastAPI on :8000 and React on :5173.

## 3. Verification (within 5 minutes of start)

Run from PowerShell:
```powershell
Get-CimInstance Win32_Process | Where-Object {
    $_.Name -like "python*.exe" -and (
        $_.CommandLine -like "*international_regime_tracker*" -or
        $_.CommandLine -like "*vix_mean_revert_brain*" -or
        $_.CommandLine -like "*night_watcher*" -or
        $_.CommandLine -like "*watchdog.py*" -or
        $_.CommandLine -like "*athena_api*"
    )
} | Select-Object ProcessId, CreationDate, CommandLine | Format-List
```

You should see one process per intended launcher.

## 4. What the watchdog will alert on

The watchdog (`brain/watchdog.py`) scans every 60 seconds via `psutil` and sends Telegram alerts on:

- **DOWN** — a registered process has been missing for 3 consecutive scans (~3 min). Format:
  `[ATHENA] {process_name} appears to be DOWN — last seen {timestamp}, lost {duration} ago.`
- **RECOVERY** — same process becomes visible again. Format:
  `[ATHENA] {process_name} is back online — pid {pid}.`
- **DAILY HEARTBEAT** — once per day at **08:00 ET**, a positive-confirmation message:
  `[ATHENA] Daily heartbeat YYYY-MM-DD HH:MM ET  alive (N/4): ...  down: ...`

Registered processes:
- `intl_regime_tracker` — matches `international_regime_tracker.py`
- `vix_brain` — matches `vix_mean_revert_brain.py`
- `night_watcher` — matches `night_watcher.py`
- `athena_api` — matches `athena_api:app`

Watchdog is **standalone** — it imports nothing from brain modules, so it cannot crash the brain.

## 5. Reading the regime profile

The intl regime tracker writes `intl_regime_profile.json` at the project root (this file is gitignored — it's a live runtime mirror; the schema lives in `brain/intl_regime_profile.py`). Brain bootstraps from it on startup.

To inspect current regime:
```powershell
Get-Content "C:\Users\afair\THE PUB\RUSTv1\athena_protocol\intl_regime_profile.json" | ConvertFrom-Json | Select-Object regime_name, seq, last_updated
```

If `regime_name` is `UNKNOWN`, the fail-closed guard tripped (probably a data drought). Drought self-heal will retry; you should see it recover within a few minutes once IB market data resumes.

## 6. Weekend / closed-market observation plan

Friday close (16:00 ET) through Monday open (09:30 ET) is the first natural drought test for the intl regime tracker since the fail-closed + drought self-heal patches went in.

**Expected behavior over the weekend:**
- IB Gateway sees no data ticks → intl_regime_tracker drought timer trips.
- Fail-closed guard flips `regime_name` to `UNKNOWN`.
- VIX brain (if running) sees UNKNOWN regime and refuses to trade. No new positions.
- Drought self-heal keeps the tracker process alive (doesn't crash).
- Sunday futures open + Monday 09:30 ET equity open → data resumes → regime classifier recomputes → regime flips back to whatever the new state is.

**If the watchdog fires DOWN alerts over the weekend** for any of the four processes, that's the source of truth — investigate.

## 7. Known issues / things to confirm Monday

- **Telegram chat ID `6881734201` currently returns "chat not found"** when the bot tries to send. This is a pre-existing config problem, NOT a code bug. To fix: open Telegram, search for `@tonecapone2bot`, send `/start`. After that, watchdog alerts and darkpool alerts will deliver. Until you do that, alerts will be logged to the watchdog console but not actually arrive on your phone.
- **Stale scheduled task `VIXBotScheduler_9AM`** has been **disabled** (was pointing at `c:\Users\afair\THE PUB\GITHubiVol\VIXXX\scheduler.py` — wrong project, exit `0x8007041B` every morning). If you intended it to run something in athena_protocol, repoint it at the right launcher and re-enable; otherwise leave disabled.
- **VX futures error** (`Error 200, reqId N: No security definition... contract: Future(symbol='VX', exchange='CFE')`) on brain boot is expected — fallback to spot VIX is wired and the brain prints `No VX futures found - will use spot VIX as fallback`.

## 8. Recovery: what to do if something dies

| Symptom | Action |
|---|---|
| Watchdog Telegram says intl_regime_tracker DOWN | Re-launch `START_INTL_REGIME_ASCII.bat`. Verify mirror file gets updated within 60s. |
| Watchdog Telegram says vix_brain DOWN | Re-launch `START_BRAIN_ASCII.bat`. Confirm `[INTL] bootstrapped from mirror: ...` appears. |
| Watchdog itself dies | The lockfile at `_watchdog.pid` will be stale. Re-launch `START_WATCHDOG_ASCII.bat`; it will detect the stale PID and start fresh. |
| IB Gateway disconnects | Restart Gateway, then re-launch all four brain processes in the order in section 2. |
