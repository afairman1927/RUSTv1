"""
ATHENA WATCHDOG
===============
Standalone process monitor. Sends Telegram alerts when expected processes die,
on recovery, and once per day as a positive heartbeat.

Design constraints:
 - DUMB: imports nothing from other brain modules. Can never crash the brain.
 - SINGLETON: lockfile prevents two instances.
 - QUIET: only alerts on state transitions + one daily heartbeat.
 - SAFE: any internal exception is caught + logged, never propagated.

Process registry: a process is considered DOWN if no python.exe (or pythonw.exe)
in the system has a CommandLine containing the registered substring for >=
DOWN_CONFIRM_CHECKS consecutive scans (~3 minutes by default).
"""

from __future__ import annotations

import os
import sys
import time
import json
import atexit
from datetime import datetime, time as dtime
from pathlib import Path

import psutil
import requests
from dotenv import load_dotenv
import pytz

# ----------------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------------
HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent                  # ...\athena_protocol
RUST_ROOT = PROJECT_ROOT.parent             # ...\RUSTv1
ENV_PATH = RUST_ROOT / ".env"

load_dotenv(ENV_PATH)

TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN", "")
TG_CHAT_ID = os.getenv("TG_CHAT_ID") or os.getenv("TELEGRAM_CHAT_ID", "")

EST = pytz.timezone("US/Eastern")

# Process registry: friendly name -> substring matched against cmdline.
# Substring must be specific enough that no other process matches it.
#
# 2026-06-04: removed night_watcher (ES/MES futures — no-futures policy)
#             added vix_overnight_gap (VIX-options overnight gap fader)
PROCESS_REGISTRY = {
    "intl_regime_tracker":   "international_regime_tracker.py",
    "vix_brain":             "vix_mean_revert_brain.py",
    "vix_overnight_gap":     "vix_overnight_gap.py",
    "athena_sniper":         "athena_sniper",           # Rust binary (matched by proc NAME, see BINARY_PROCS)
    "regime_trans_detector": "regime_transition_detector.py",
    "session_reporter":      "session_reporter.py",
    "athena_api":            "live_api:app",            # uvicorn cmdline form (api.live_api:app on :8001)
}

# Registry entries that are NATIVE binaries (not python). These are matched
# against the process NAME (and cmdline) instead of being filtered out by the
# python-only gate in scan_processes(). Fixes athena_sniper.exe never matching.
BINARY_PROCS = {"athena_sniper"}

CHECK_INTERVAL_SEC = 60
DOWN_CONFIRM_CHECKS = 3                # ~3 min before declaring DOWN
DAILY_HEARTBEAT_TIME = dtime(8, 0)     # 08:00 ET
HEARTBEAT_WINDOW_SEC = 90              # fire if we land within +/- this window

# Semantic trade-gate watcher: detect "trading blocked even though brain is
# alive" — e.g. intl regime stuck in UNKNOWN for the whole RTH session.
INTL_MIRROR_PATH = PROJECT_ROOT / "intl_regime_profile.json"
GATE_CLOSED_ALERT_AFTER_SEC = 10 * 60          # 10 min of enable_trading=false
GATE_ACTIVE_WINDOWS_ET = (                     # (start, end) ET windows where we expect trading
    (dtime(3, 0),  dtime(4, 0)),               # premarket VIX-options open band
    (dtime(4, 0),  dtime(5, 30)),              # overnight gap AM entry window
    (dtime(9, 30), dtime(16, 15)),             # RTH + post-close grace (VIX options trade to 16:15)
    (dtime(15, 30),dtime(16, 15)),             # overnight gap PM entry window
)

LOCK_PATH = PROJECT_ROOT / "_watchdog.pid"
STATE_PATH = PROJECT_ROOT / "_watchdog_state.json"


# ----------------------------------------------------------------------------
# Singleton lock
# ----------------------------------------------------------------------------
def acquire_lock() -> bool:
    """Returns True if lock acquired; False if another watchdog appears alive."""
    if LOCK_PATH.exists():
        try:
            existing_pid = int(LOCK_PATH.read_text().strip())
            if psutil.pid_exists(existing_pid):
                # Confirm the process is actually a python running watchdog
                try:
                    p = psutil.Process(existing_pid)
                    cmd = " ".join(p.cmdline() or [])
                    if "watchdog.py" in cmd:
                        print(f"[WATCHDOG] Another instance already running (pid {existing_pid}). Exiting.")
                        return False
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
        except Exception:
            pass
    try:
        LOCK_PATH.write_text(str(os.getpid()))
        atexit.register(_release_lock)
        return True
    except Exception as e:
        print(f"[WATCHDOG] Could not write lockfile: {e}")
        return False


def _release_lock():
    try:
        if LOCK_PATH.exists():
            LOCK_PATH.unlink()
    except Exception:
        pass


# ----------------------------------------------------------------------------
# Telegram
# ----------------------------------------------------------------------------
def send_telegram(text: str) -> bool:
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print(f"[WATCHDOG] Telegram creds missing — would have sent: {text}")
        return False
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage",
            json={"chat_id": TG_CHAT_ID, "text": text},
            timeout=8,
        )
        if r.status_code == 200:
            return True
        print(f"[WATCHDOG] Telegram HTTP {r.status_code}: {r.text[:200]}")
        return False
    except Exception as e:
        print(f"[WATCHDOG] Telegram dispatch failed: {e}")
        return False


# ----------------------------------------------------------------------------
# Process scan
# ----------------------------------------------------------------------------
def scan_processes() -> dict:
    """Returns {friendly_name: (pid|None, cmdline|None)}."""
    found = {name: (None, None) for name in PROCESS_REGISTRY}
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            nm = (proc.info.get("name") or "").lower()
            cmd = " ".join(proc.info.get("cmdline") or [])
            # Accept any python-like exe: python.exe, pythonw.exe, python3.13.exe, etc.
            is_python = nm.startswith("python") and (nm.endswith(".exe") or nm in ("python", "python3"))
            for fname, needle in PROCESS_REGISTRY.items():
                if found[fname][0] is not None:
                    continue
                if fname in BINARY_PROCS:
                    # Native binary (e.g. Rust athena_sniper.exe): match the
                    # process name or cmdline regardless of the python gate.
                    if needle in nm or needle in cmd:
                        found[fname] = (proc.info["pid"], cmd or nm)
                elif is_python and needle in cmd:
                    found[fname] = (proc.info["pid"], cmd)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return found


# ----------------------------------------------------------------------------
# Persistent state
# ----------------------------------------------------------------------------
def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text())
        except Exception:
            pass
    return {
        "miss_counts": {name: 0 for name in PROCESS_REGISTRY},
        "down_alerted": {name: False for name in PROCESS_REGISTRY},
        "last_seen": {name: None for name in PROCESS_REGISTRY},
        "last_heartbeat_date": None,
        # Semantic trade-gate state (added 2026-06-03)
        "gate_last_enabled_iso": None,    # ISO ts of most recent enable_trading=True
        "gate_alerted": False,            # have we sent a CLOSED alert for current outage?
    }


def save_state(state: dict) -> None:
    try:
        STATE_PATH.write_text(json.dumps(state, indent=2, default=str))
    except Exception as e:
        print(f"[WATCHDOG] Could not save state: {e}")


# ----------------------------------------------------------------------------
# Main loop
# ----------------------------------------------------------------------------
def maybe_daily_heartbeat(state: dict, found: dict) -> None:
    now_et = datetime.now(EST)
    today_str = now_et.strftime("%Y-%m-%d")
    if state.get("last_heartbeat_date") == today_str:
        return
    target = now_et.replace(
        hour=DAILY_HEARTBEAT_TIME.hour,
        minute=DAILY_HEARTBEAT_TIME.minute,
        second=0,
        microsecond=0,
    )
    delta = abs((now_et - target).total_seconds())
    if delta > HEARTBEAT_WINDOW_SEC:
        # Only fire within window; if window already passed for today, mark
        # heartbeat consumed so we don't fire late and don't fire next minute.
        if now_et > target and delta > HEARTBEAT_WINDOW_SEC:
            # Window already past — still mark so we don't spam later
            state["last_heartbeat_date"] = today_str
        return
    alive = [n for n, (pid, _) in found.items() if pid]
    dead = [n for n, (pid, _) in found.items() if pid is None]
    msg = (
        f"[ATHENA] Daily heartbeat {now_et.strftime('%Y-%m-%d %H:%M ET')}\n"
        f"  alive ({len(alive)}/{len(PROCESS_REGISTRY)}): {', '.join(alive) or 'none'}\n"
        f"  down: {', '.join(dead) or 'none'}"
    )
    send_telegram(msg)
    state["last_heartbeat_date"] = today_str


def fmt_duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h {(seconds % 3600) // 60}m"
    return f"{seconds // 86400}d {(seconds % 86400) // 3600}h"


def _in_gate_active_window(now_et: datetime) -> bool:
    """True if current ET time is inside any window where we expect trading enabled."""
    # Skip weekends (Sat=5, Sun=6)
    if now_et.weekday() >= 5:
        return False
    t = now_et.time()
    for start, end in GATE_ACTIVE_WINDOWS_ET:
        if start <= t <= end:
            return True
    return False


def _read_intl_mirror() -> dict | None:
    """Return parsed mirror JSON or None on any failure (never raises)."""
    try:
        if not INTL_MIRROR_PATH.exists():
            return None
        return json.loads(INTL_MIRROR_PATH.read_text())
    except Exception:
        return None


def check_trade_gate(state: dict, now_et: datetime) -> None:
    """Semantic alert: trade gate stuck CLOSED during an active window.

    Reads intl_regime_profile.json and tracks how long enable_trading has been
    False. Fires a Telegram alert once per outage if gating exceeds
    GATE_CLOSED_ALERT_AFTER_SEC during an active window. Sends a paired REOPENED
    alert on the recovery transition.
    """
    mirror = _read_intl_mirror()
    if mirror is None:
        return  # missing/unparseable — process watcher will handle tracker death

    try:
        enable_trading = bool(mirror.get("profile", {}).get("enable_trading", False))
        regime = mirror.get("regime", "?")
        sides = mirror.get("profile", {}).get("allowed_sides", []) or []
        degenerate = bool(mirror.get("evidence", {}).get("degenerate", False))
        warming_up = "warming" in str(mirror.get("regime_label", "")).lower()
        mirror_mtime = INTL_MIRROR_PATH.stat().st_mtime
        mirror_age_s = max(0.0, time.time() - mirror_mtime)
    except Exception:
        return

    if enable_trading:
        # Gate is open. Record time, send REOPENED alert if we previously alerted CLOSED.
        state["gate_last_enabled_iso"] = now_et.isoformat()
        if state.get("gate_alerted"):
            send_telegram(
                f"[ATHENA] Trade gate REOPENED — regime={regime}, "
                f"sides={sides}."
            )
            state["gate_alerted"] = False
        return

    # Gate is closed. Only consider alerting during an active window.
    if not _in_gate_active_window(now_et):
        return

    last_enabled_iso = state.get("gate_last_enabled_iso")
    if not last_enabled_iso:
        # Never seen it open since watchdog started — anchor "now" so we don't
        # alert instantly on watchdog boot; we want >=10 min of OBSERVED closure.
        state["gate_last_enabled_iso"] = now_et.isoformat()
        return

    try:
        last_dt = datetime.fromisoformat(last_enabled_iso)
    except Exception:
        state["gate_last_enabled_iso"] = now_et.isoformat()
        return

    closed_for = (now_et - last_dt).total_seconds()
    if closed_for < GATE_CLOSED_ALERT_AFTER_SEC:
        return
    if state.get("gate_alerted"):
        return  # already alerted for this outage

    send_telegram(
        f"[ATHENA] Trade gate CLOSED during RTH — "
        f"regime={regime}, degenerate={degenerate}, warming_up={warming_up}, "
        f"mirror_age={int(mirror_age_s)}s. "
        f"Brain has been blocked for {fmt_duration(closed_for)}."
    )
    state["gate_alerted"] = True


def main_loop() -> None:
    state = load_state()
    print(f"[WATCHDOG] Online. Monitoring {len(PROCESS_REGISTRY)} processes: "
          f"{', '.join(PROCESS_REGISTRY.keys())}")
    send_telegram(
        f"[ATHENA] Watchdog online — monitoring {len(PROCESS_REGISTRY)} processes "
        f"({', '.join(PROCESS_REGISTRY.keys())}). PID {os.getpid()}."
    )

    while True:
        try:
            now_et = datetime.now(EST)
            found = scan_processes()

            for name in PROCESS_REGISTRY:
                pid, _cmd = found[name]
                if pid is not None:
                    # Alive
                    state["last_seen"][name] = now_et.isoformat()
                    if state["down_alerted"].get(name):
                        send_telegram(
                            f"[ATHENA] {name} is back online — pid {pid}."
                        )
                        state["down_alerted"][name] = False
                    state["miss_counts"][name] = 0
                else:
                    # Missing this scan
                    state["miss_counts"][name] = state["miss_counts"].get(name, 0) + 1
                    if (
                        state["miss_counts"][name] >= DOWN_CONFIRM_CHECKS
                        and not state["down_alerted"].get(name)
                    ):
                        last_seen = state["last_seen"].get(name)
                        if last_seen:
                            try:
                                last_dt = datetime.fromisoformat(last_seen)
                                lost = fmt_duration((now_et - last_dt).total_seconds())
                                ls_str = last_dt.strftime("%Y-%m-%d %H:%M ET")
                            except Exception:
                                lost = "?"
                                ls_str = last_seen
                        else:
                            lost = "n/a"
                            ls_str = "never seen by watchdog"
                        send_telegram(
                            f"[ATHENA] {name} appears to be DOWN — "
                            f"last seen {ls_str}, lost {lost} ago."
                        )
                        state["down_alerted"][name] = True

            check_trade_gate(state, now_et)
            maybe_daily_heartbeat(state, found)
            save_state(state)

        except Exception as e:
            print(f"[WATCHDOG] loop error: {e}")

        time.sleep(CHECK_INTERVAL_SEC)


if __name__ == "__main__":
    if not acquire_lock():
        sys.exit(0)
    try:
        main_loop()
    except KeyboardInterrupt:
        print("[WATCHDOG] interrupted, exiting cleanly.")
