# Athena — Total System State
**As of:** 2026-08-28 · **Scope:** both stacks (`athena_protocol/` v1 and `athena_protocol/RUSTv2/`)

---

## TL;DR

You are running **two stacks**, and you have been reasoning about the wrong one.

- **v1** (`athena_protocol/` root) — **dead since 2026-06-04 02:59**. Superseded. Its frozen `UNKNOWN` regime is a historical artifact, not a live fault.
- **v2** (`RUSTv2/`) — **the real system.** 7 Python daemons + 1 Rust binary. Ran continuously until **02:23:32 this morning**, then all eight stopped at the same instant.

**The regime identifier is not broken and never needed rebuilding.** v2's tracker published `GLOBAL_RISK_ON` with live cross-asset evidence at 02:23 today, sequence number **73,034**.

**Git did not cause the outage** and the "undo" would have been the only destructive act of the night.

The one real gap: **the regime is decorative in the screeners.** The VIX brain consumes it properly; the scanners just print it beside their output.

---

## 1. The two stacks

| | v1 `athena_protocol/` | v2 `RUSTv2/` |
|---|---|---|
| Status | Dead since 2026-06-04 | Live until 2026-08-28 02:23 |
| Under git | No (not a repo) | Yes, `master`, 3 commits |
| Supervised procs | 4 | 8 |
| Regime state | `UNKNOWN`, seq 11,441, degenerate | `GLOBAL_RISK_ON`, seq 73,034, live |
| Brain size | `vix_mean_revert_brain.py` 64 KB | same file, **145 KB** |
| Tracker size | 55 KB (Jun 23) | **63 KB** (newer still) |
| Watchdog | Alerts only, cannot restart | Restarts, RTH-gated |

v1's `brain/` has ~20 orphaned experiments. v2 added modules v1 never had: `book_gauge`, `spread_capture_book`, `universe_selection`, `regime_transition_detector`, `sector_flow_scanner`, `antigravity_scanner`, `vix_regime_forecaster`, `vix_playbook`, `athena_learn_counterfactual`, `mean_reversion_screener`, `mr_dashboard`, `discretionary_log`, `trade_analyzer`.

**v1 is an archive.** Treat it as read-only history.

---

## 2. v2 architecture — what actually runs

Started by `ATHENA_START_ALL.bat` (the desktop Start button, supersedes `LAUNCH_ATHENA_HEADLESS.bat` as of 2026-07-02). Runs non-elevated on pinned Store Python 3.13 via `pythonw.exe`. Every brain uses `ResilientIB` (`brain/ib_conn.py`).

**Boot order:**

1. **IBC + IB Gateway** — launches `C:\IBC\athena_gateway_cycle.bat` if port 4002 is not already open. Auto-login, 1–2 min. Skipped if Gateway is already up.
2. **`watchdog.py`** — supervisor
3. **`international_regime_tracker.py`** — the regime engine
4. **`antigravity_scanner.py`** — regime-aware ticker scanner feeding the brain (added 2026-07-03)
5. **`api_screener.py`** — screener UI on `http://127.0.0.1:8080` *(started but NOT supervised)*
6. **`session_reporter.py`** — session reports → `reports/{LA,NYC,LONDON,ABU_DHABI}/`
7. **`regime_transition_detector.py`** — regime transition forecasting
8. **`vix_mean_revert_brain.py`** — the day brain (145 KB)
9. **`vix_overnight_gap.py`** — the overnight gap brain
10. **`athena_status_monitor.py`** — visible STATUS window
11. Post-boot: counts IB clients on 4002, checks all 7 daemons alive, **alerts on duplicates**

**Supervised set** (`brain/watchdog.py` `PROCESS_REGISTRY`): `intl_regime_tracker`, `vix_brain`, `vix_overnight_gap`, `athena_sniper` (Rust, matched by process name), `regime_trans_detector`, `session_reporter`, `antigravity_scanner`.

`athena_api` (`live_api:app`) was **retired 2026-06-28** — no launcher ever started it, so monitoring it produced a perpetual false-DOWN.

**Stop:** `ATHENA_KILL_ALL.bat`. Also present: `School/kill_day.ps1`, `RESTART_INTL_TRACKER.bat`, `RESTART_WATCHDOG.bat`.

---

## 3. Current state — everything is down

All eight processes stopped at the **identical** timestamp:

```
"last_seen": { every process → "2026-08-28T02:23:32.880688-04:00" }
```

The watchdog logged healthy every five minutes right up to the end, with no error, no traceback, no degradation:

```
02:20:52 [INFO] RTH=False IBC=False GW=True API=True BRAIN=True STATE=True
02:20:52 [INFO] Outside RTH window - monitor only, no auto-recovery
```

**Read:** processes do not crash in unison to the microsecond. A single shared timestamp across eight independent processes is a machine-level event — sleep, reboot, power, or session termination — or a script that killed the whole tree.

**Two reasons it did not come back on its own:**

1. The watchdog is deliberately **monitor-only outside RTH**. At 02:23 it was outside the window by design and would not have auto-recovered anything.
2. Nothing re-runs `ATHENA_START_ALL.bat` on boot unless you have it registered in Task Scheduler or the Startup folder.

**Suspects to check:** `School/kill_day.ps1`, and Task Scheduler — you have a backup XML for `Athena_MR_Screener_Respawner` (2026-07-30).

```
schtasks /query /fo LIST /v | findstr /i athena
```

Also note `IBC=False` in every tick while `GW=True` — Gateway was up but the watchdog did not see IBC supervising it.

---

## 4. Git — innocent, and the undo was the actual risk

**Full reflog. Three entries, all commits, nothing else:**

```
93df984 HEAD@{0}: commit: fix(Security_Guard): run standalone - Notion reporting now optional
287c522 HEAD@{1}: commit: feat(School): add Security_Guard Notion Worker + local heartbeat watchdog
ff7b0ff HEAD@{2}: commit (initial): Initial commit: Athena RUSTv2
```

No `reset`, no `checkout`, no `clean`, no `rebase`, no `stash`. **Git has never modified a working file in this repo.**

**What the commits contain:**
- `287c522` — `School/Security_Guard/` skill docs (`.md`) and TypeScript examples (`.ts`), plus `.gitignore`. No runtime code.
- `93df984` — exactly one file, `School/Security_Guard/local/send_heartbeat.ps1`, +19/−5.

Neither touches the brain, tracker, sniper, screener, or API path.

> ### ⚠️ Do not "undo the entire thing"
> The working tree currently holds **20+ uncommitted modified files**, including
> `api/live_api.py`, `brain/mean_reversion_screener.py`, `_dynamic_universe.json`,
> `brain/learned_scanner.json`, and twelve `_spread_capture_snapshots/*.json`.
>
> `git reset --hard` or `git checkout .` destroys all of them permanently. There is
> no stash and no second copy. Commit or stash before any reversal, and there is
> currently no reason to reverse anything.

**`send_heartbeat.ps1` is worth a second look** — it is written to *restart anything that is down*, and is meant to be registered with Task Scheduler. If it was registered last night with restart enabled, it is a new actor in the process tree. Run it with `-NoRestart` first.

---

## 5. The regime pipeline — the one real gap

**Live mirror, written 02:23 today:**

```json
"seq": 73034,
"regime": "GLOBAL_RISK_ON",
"regime_label": "Synchronized global bid, USD soft, credit tight",
"evidence": { "eem_ret_n": 0.00089, "fxy_ret_n": 0.0026, "tlt_ret_n": 6e-05,
              "ief_ret_n": 5e-05, "gld_ret_n": 0.0004, "dispersion": 0.00139,
              "vol_ratio": 0.3, "vol_spike": false, "corr_eq_usd": null,
              "hard_trigger": false, "decouple_latched": false },
"profile": { "signal_threshold_z": 1.3, "allowed_sides": ["CALL","PUT"],
             "enable_trading": true }
```

Non-zero cross-asset returns, real dispersion, trading enabled, and every field from the Jun 23 fast-stress rewrite (`vol_ratio`, `vol_spike`, `corr_eq_usd`, `hard_trigger`, `decouple_latched`) populated. **This subsystem works.**

**Who actually consumes it:**

| Consumer | Depth | Reality |
|---|---|---|
| `vix_mean_revert_brain.py` | **Deep** | Imports `IntlRegime`, `read_mirror`, `regime_from_payload`, `profile_from_payload`. Acts on the profile. |
| `antigravity_scanner.py` | Shallow | Holds `REGIME_FILE` path constant only. |
| `sector_flow_scanner.py` | **Decorative** | Source comment: *"intl_regime_profile.json (informational only, embedded in output)"* |
| `mean_reversion_screener.py` | **Decorative** | Embeds `intl_regime` in state and prints it. Does not steer the scan. |

**This is the gap.** The regime call reaches the screeners and then does nothing. It gets printed next to the results instead of deciding what the results are. Only the VIX brain closes the loop.

`sector_flow_scanner.py` is a **library**, not a daemon — imported by `antigravity_scanner.py`, `mr_backfill_gap.py`, and `research/studies/S002-sector-universe-gates/`. No launcher starts it.

---

## 6. Built tonight

**`brain/regime_screener_map.py`** — maps `IntlRegime` + stress rank 0–5 onto screener parameters. Pure stdlib, no `ib_insync`, self-tests offline.

```
 rk  REGIME               POSTURE   LIVE    MIN MCAP    RV  SEC  TOPN
 -1  UNKNOWN              DARK      no          $10B   3.0    1     5
  0  GLOBAL_RISK_ON       WIDE      YES        $200M   1.5    4    15
  1  RECOVERY_RALLY       CLOSE     YES        $300M   1.8    3    12
  1  US_LEADERSHIP        WIDE      YES        $500M   1.6    3    12
  2  GLOBAL_DECOUPLE      NARROW    YES          $1B   2.0    2    10
  3  USD_STRESS           BACK_OFF  YES          $2B   2.2    2     8
  4  CORRELATION_BREAK    OBSERVE   no          $10B   3.0    1     5
  4  FLIGHT_TO_QUALITY    BACK_OFF  YES          $5B   2.5    2     6
  5  GLOBAL_STRESS        PARKED    no          $10B   3.0    1     5
```

Guarantees enforced by its own self-test:
- Rising stress can never loosen `min_market_cap` / `min_relative_volume`, nor widen `max_symbols` / `max_live_candidates`.
- `UNKNOWN`, `GLOBAL_STRESS`, `CORRELATION_BREAK` can never enable live signals.
- The tracker's veto is absolute — `enable_trading=False` or empty `allowed_sides` forces live signals off regardless of regime.

**Currently written against v1's paths.** Needs repointing at `RUSTv2/` — a path change, not a rewrite.

---

## 7. Open items

**Immediate**
1. Bring v2 back up — `ATHENA_START_ALL.bat`. Watch the duplicate-daemon check at the end.
2. Find what stopped it at 02:23 — Task Scheduler, `kill_day.ps1`, sleep settings.
3. Do **not** reverse the git commits. Commit or stash the 20+ dirty files first if you touch git at all.

**The actual project**
4. Repoint `regime_screener_map.py` at v2.
5. Close the loop: make `sector_flow_scanner` / `mean_reversion_screener` *consume* the regime profile instead of embedding it. This is the storm-truck wire.
6. Report mode for testing, live mode for running — with live gated on the tracker's veto.

**Infrastructure debt**
7. Register `ATHENA_START_ALL.bat` for boot so a reboot restores the stack, not just the dashboard.
8. Decide whether the RTH-only auto-recovery gate is right — it means any overnight outage persists until morning by design.
9. `send_heartbeat.ps1` and `watchdog.py` are now two supervisors with overlapping duties. Pick one, or scope them explicitly, before they start fighting over the same processes.

---

## 8. Not yet assessed

Stated plainly so it does not get mistaken for a clean bill of health:

- **Strategy edge.** The 2026-06-01 v1 audit found the VIX mean-reversion strategy break-even-to-negative on real data versus +16.7% on synthetic. That was v1's engine. v2's brain is 145 KB against v1's 64 KB — materially different code. **The edge has not been re-validated on v2 and should not be assumed.**
- v2 backtest results, `research/studies/`, and the `School/` autopilot layer were not reviewed tonight.
- The Rust sniper's current state was not inspected.
