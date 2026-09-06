#!/usr/bin/env python3
"""
Athena v2 Live API
==================
Standalone FastAPI server for the live trading dashboard.
Reads state files written by the RUSTv2 brain (one level up in RUSTv2/).

Run from RUSTv2/:
    uvicorn api.live_api:app --port 8001 --reload

Or via START_LIVE_API.bat
"""

import asyncio
import json
import os
import sys
import subprocess
import logging
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional

from fastapi import FastAPI, BackgroundTasks, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import psutil

# ─────────────────────────────────────────────────────────────────────────────
# Paths — all relative to RUSTv2/  (one level up from api/)
# ─────────────────────────────────────────────────────────────────────────────

V2_ROOT          = Path(__file__).parent.parent          # = RUSTv2/
BRAIN_STATE_JSON = V2_ROOT / "_vix_brain_state.json"
VIX_HISTORY_JSON = V2_ROOT / "_vix_bb_history.json"
REGIME_JSON      = V2_ROOT / "intl_regime_profile.json"
TRADES_JSON      = V2_ROOT / "vix_trades.json"
WATCHDOG_JSON    = V2_ROOT / "_watchdog_state.json"
OVERRIDES_JSON   = V2_ROOT / "brain_overrides.json"
BRAIN_SCRIPT     = V2_ROOT / "brain" / "vix_mean_revert_brain.py"
BRAIN_LOG        = V2_ROOT / "_vix_brain.log"
JOURNAL_JSON     = V2_ROOT / "_trading_journal.json"

# ─────────────────────────────────────────────────────────────────────────────
# App
# ─────────────────────────────────────────────────────────────────────────────

app = FastAPI(title="Athena v2 Live API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost:3000", "http://localhost:5174"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# WebSocket manager
# ─────────────────────────────────────────────────────────────────────────────

class ConnectionManager:
    def __init__(self):
        self.active: list[WebSocket] = []

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self.active.append(ws)

    def disconnect(self, ws: WebSocket):
        if ws in self.active:
            self.active.remove(ws)


ws_manager = ConnectionManager()

# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _read_json(path: Path):
    try:
        if path.exists():
            with open(path) as f:
                return json.load(f)
    except Exception:
        pass
    return None


def _read_journal() -> list:
    data = _read_json(JOURNAL_JSON)
    return data if isinstance(data, list) else []


def _write_journal(entries: list) -> None:
    """Atomic replace — the journal is the only record of these trades, so a
    crash mid-write must not truncate it."""
    tmp = JOURNAL_JSON.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(entries, indent=2))
    tmp.replace(JOURNAL_JSON)


# Serialises read-modify-write cycles so two rapid submits cannot clobber
# each other (each handler rewrites the whole list).
journal_lock = asyncio.Lock()


async def _live_payload() -> dict:
    brain   = _read_json(BRAIN_STATE_JSON)
    regime  = _read_json(REGIME_JSON)
    history = _read_json(VIX_HISTORY_JSON) or []
    return {"brain": brain, "regime": regime, "vix_history": history}

# ─────────────────────────────────────────────────────────────────────────────
# Pydantic models
# ─────────────────────────────────────────────────────────────────────────────

class JournalEntry(BaseModel):
    id:     Optional[int]   = None      # assigned server-side when absent
    date:   str
    time:   str
    ticker: str
    side:   str
    qty:    float = 1.0
    entry:  Optional[float] = None
    exit:   Optional[float] = None
    pnl:    Optional[float] = None
    notes:  str = ""


class JournalImport(BaseModel):
    entries: list[JournalEntry]


class LiveParamsRequest(BaseModel):
    bb_period:             Optional[int]   = None
    bb_std_multiplier:     Optional[float] = None
    exit_band_tol:         Optional[float] = None
    cooldown_sec:          Optional[int]   = None
    max_concurrent:        Optional[int]   = None
    min_entry_premium:     Optional[float] = None
    max_vvix:              Optional[float] = None
    peak_give_back_frac:   Optional[float] = None
    trend_slope_threshold: Optional[float] = None
    trend_watch_min:       Optional[int]   = None
    daily_loss_limit:      Optional[float] = None

# ─────────────────────────────────────────────────────────────────────────────
# Endpoints
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/")
async def root():
    return {
        "name": "Athena v2 Live API",
        "v2_root": str(V2_ROOT),
        "docs": "http://localhost:8001/docs",
        "ws": "ws://localhost:8001/ws/live",
        "dashboard": "http://localhost:8001/ui/BRAIN_STATUS.html",
    }


@app.get("/health")
async def health():
    return {"status": "healthy", "timestamp": datetime.now().isoformat()}


@app.websocket("/ws/live")
async def websocket_live(ws: WebSocket):
    """Push live payload every 2s."""
    await ws_manager.connect(ws)
    try:
        while True:
            await ws.send_json(await _live_payload())
            await asyncio.sleep(2)
    except (WebSocketDisconnect, Exception):
        ws_manager.disconnect(ws)


@app.get("/api/live/state")
async def live_state():
    return await _live_payload()


@app.get("/api/live/trades")
async def live_trades():
    if not TRADES_JSON.exists():
        return {"trades": []}
    try:
        data = json.loads(TRADES_JSON.read_text())
        trades = data if isinstance(data, list) else [data]
        return {"trades": trades[-100:]}
    except Exception:
        return {"trades": []}


@app.get("/api/live/processes")
async def live_processes():
    watchdog = _read_json(WATCHDOG_JSON)
    running: Dict[str, dict] = {}
    targets = {
        "vix_brain":    "vix_mean_revert_brain",
        "intl_tracker": "international_regime_tracker",
        "sniper":       "athena_sniper",
        "watchdog":     "watchdog",
    }
    for proc in psutil.process_iter(["pid", "cmdline", "status", "cpu_percent", "memory_percent"]):
        try:
            cmdline = " ".join(proc.info["cmdline"] or [])
            for label, token in targets.items():
                if token in cmdline and label not in running:
                    running[label] = {
                        "pid":     proc.info["pid"],
                        "status":  proc.info["status"],
                        "cpu_pct": round(proc.info["cpu_percent"] or 0.0, 1),
                        "mem_pct": round(proc.info["memory_percent"] or 0.0, 1),
                    }
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return {"processes": running, "watchdog": watchdog}


@app.post("/api/live/params")
async def update_params(request: LiveParamsRequest):
    """Write param overrides — brain picks them up within 30s."""
    params = {k: v for k, v in request.model_dump().items() if v is not None}
    if not params:
        raise HTTPException(status_code=400, detail="No params provided")
    OVERRIDES_JSON.write_text(json.dumps({
        "written_at": datetime.now().isoformat(),
        "params": params,
    }, indent=2))
    return {"status": "ok", "params": params, "message": "Brain will apply within 30s"}


@app.post("/api/live/restart-brain")
async def restart_brain(background_tasks: BackgroundTasks):
    """Terminate the brain process and restart it."""
    killed = []
    for proc in psutil.process_iter(["pid", "cmdline"]):
        try:
            if "vix_mean_revert_brain" in " ".join(proc.info["cmdline"] or []):
                proc.terminate()
                killed.append(proc.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    async def _spawn():
        await asyncio.sleep(2)
        try:
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
            with open(BRAIN_LOG, "a") as log_fh:
                subprocess.Popen(
                    [sys.executable, str(BRAIN_SCRIPT)],
                    cwd=str(BRAIN_SCRIPT.parent),
                    stdout=log_fh,
                    stderr=subprocess.STDOUT,
                    creationflags=flags,
                )
        except Exception as e:
            logger.error(f"Brain restart failed: {e}")

    background_tasks.add_task(_spawn)
    return {"status": "ok", "killed_pids": killed, "message": "Brain restarting in 2s"}


# ─────────────────────────────────────────────────────────────────────────────
# Trading journal — manual discretionary trade log, backs BRAIN_STATUS.html.
# Unrelated to spread_capture_journal.jsonl, which the scan feed owns.
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/journal")
async def journal_list():
    entries = _read_journal()
    return {"entries": entries, "path": str(JOURNAL_JSON), "count": len(entries)}


@app.post("/api/journal")
async def journal_add(entry: JournalEntry):
    async with journal_lock:
        entries = _read_journal()
        rec = entry.model_dump()
        if rec.get("id") is None:
            rec["id"] = int(datetime.now().timestamp() * 1000)
        # Client ids are wall-clock ms and can collide across devices/tabs.
        while any(e.get("id") == rec["id"] for e in entries):
            rec["id"] += 1
        entries.append(rec)
        _write_journal(entries)
    return {"status": "ok", "entry": rec, "count": len(entries)}


@app.delete("/api/journal/{entry_id}")
async def journal_delete(entry_id: int):
    async with journal_lock:
        entries = _read_journal()
        kept = [e for e in entries if e.get("id") != entry_id]
        if len(kept) == len(entries):
            raise HTTPException(status_code=404, detail=f"No entry with id {entry_id}")
        _write_journal(kept)
    return {"status": "ok", "deleted": entry_id, "count": len(kept)}


@app.post("/api/journal/import")
async def journal_import(payload: JournalImport):
    """One-shot migration from the old browser-localStorage journal. Skips ids
    already on disk, so re-running it cannot duplicate entries."""
    async with journal_lock:
        entries = _read_journal()
        have = {e.get("id") for e in entries}
        added = [r for r in (e.model_dump() for e in payload.entries)
                 if r.get("id") is not None and r["id"] not in have]
        if added:
            entries.extend(added)
            entries.sort(key=lambda e: (e.get("date", ""), e.get("time", "")))
            _write_journal(entries)
    return {"status": "ok", "imported": len(added),
            "skipped": len(payload.entries) - len(added), "count": len(entries)}



# ─────────────────────────────────────────────────────────────────────────────
# Dashboard v2 endpoints — new for ATHENA_COMMAND.html
# ─────────────────────────────────────────────────────────────────────────────

# Add brain/ to sys.path so we can import lib.* utilities
_BRAIN_DIR = V2_ROOT / "brain"
if str(_BRAIN_DIR) not in sys.path:
    sys.path.insert(0, str(_BRAIN_DIR))

from lib.journal import read_jsonl
from lib.state import load_state

# Journal name → file path mapping
_JOURNAL_MAP = {
    "mean_reversion_triggers": V2_ROOT / "mean_reversion_triggers.jsonl",
    "mean_reversion_journal":  V2_ROOT / "mean_reversion_journal.jsonl",
    "spread_capture":          V2_ROOT / "spread_capture_journal.jsonl",
    "universe_selection":      V2_ROOT / "universe_selection.jsonl",
    "vix_playbook_signals":    V2_ROOT / "vix_playbook_signals.jsonl",
}

# Log file name → path mapping
_LOG_MAP = {
    "vix_brain_log":      V2_ROOT / "_vix_brain.log",
    "vix_brain_err":      V2_ROOT / "_vix_brain.err",
    "intl_tracker_err":   V2_ROOT / "_intl_tracker.err",
    "overnight_gap_log":  V2_ROOT / "_overnight_gap.log",
    "overnight_gap_err":  V2_ROOT / "_overnight_gap.err",
    "watchdog_log":       V2_ROOT / "_watchdog.log",
    "watchdog_err":       V2_ROOT / "_watchdog.err",
    "mr_screener_log":    V2_ROOT / "_mr_screener.log",
    "mr_screener_err":    V2_ROOT / "_mr_screener.err",
    "sniper_log":         V2_ROOT / "_sniper.log",
    "sniper_err":         V2_ROOT / "_sniper.err",
    "regime_trans_err":   V2_ROOT / "_regime_trans.err",
    "antigravity_log":    V2_ROOT / "_antigravity.log",
    "antigravity_err":    V2_ROOT / "_antigravity.err",
    "athena_learn_log":   V2_ROOT / "_athena_learn.log",
}

OPERATOR_OVERRIDES = V2_ROOT / "operator_overrides.json"
MANUAL_WATCHLIST   = V2_ROOT / "manual_watchlist.json"
MR_STATE_JSON      = V2_ROOT / "_mean_reversion_live_state.json"
OVERNIGHT_STATE    = V2_ROOT / "_vix_overnight_state.json"


@app.get("/api/live/regime")
async def live_regime():
    """Full regime snapshot — local VIX regime + international profile."""
    brain = load_state(BRAIN_STATE_JSON, default={})
    intl = load_state(REGIME_JSON, default={})
    return {
        "vix_regime": brain.get("regime"),
        "intl_regime": intl.get("regime"),
        "intl_label": intl.get("regime_label"),
        "intl_evidence": intl.get("evidence"),
        "intl_profile": intl.get("profile"),
        "intl_ts": intl.get("ts"),
        "intl_seq": intl.get("seq"),
    }


@app.get("/api/live/pnl")
async def live_pnl(period: str = "daily"):
    """P&L breakdown computed from vix_trades.json."""
    trades = load_state(TRADES_JSON, default=[])
    if not isinstance(trades, list):
        trades = []

    # Compute P&L per trade
    pnl_records = []
    for t in trades:
        pnl_val = t.get("premium_pnl", t.get("pnl", 0.0))
        entry_ts = t.get("entry_timestamp")
        exit_ts = t.get("exit_timestamp") or entry_ts
        try:
            dt = datetime.fromtimestamp(float(exit_ts or entry_ts or 0))
        except Exception:
            continue
        pnl_records.append({
            "date": dt.strftime("%Y-%m-%d"),
            "week": f"{dt.year}-W{dt.isocalendar().week:02d}",
            "month": dt.strftime("%Y-%m"),
            "pnl": float(pnl_val) if pnl_val else 0.0,
            "side": t.get("side", ""),
            "strategy": t.get("strategy", "vix_mr"),
        })

    # Aggregate by period
    buckets: Dict[str, float] = {}
    for r in pnl_records:
        key = r.get(period[:5], r["date"])  # daily→date, week→week, month→month
        buckets[key] = buckets.get(key, 0.0) + r["pnl"]

    total_pnl = sum(r["pnl"] for r in pnl_records)
    wins = sum(1 for r in pnl_records if r["pnl"] > 0)
    losses = sum(1 for r in pnl_records if r["pnl"] < 0)

    return {
        "period": period,
        "buckets": dict(sorted(buckets.items())),
        "total_pnl": round(total_pnl, 4),
        "trade_count": len(pnl_records),
        "wins": wins,
        "losses": losses,
        "win_rate": round(wins / max(wins + losses, 1), 4),
    }


@app.get("/api/journals/{book}")
async def journal_read(book: str, last_n: int = 100):
    """Read any JSONL journal by book name."""
    if book not in _JOURNAL_MAP:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown journal '{book}'. Available: {list(_JOURNAL_MAP.keys())}",
        )
    path = _JOURNAL_MAP[book]
    records = read_jsonl(path, last_n=last_n)
    return {"book": book, "count": len(records), "records": records}


@app.get("/api/live/logs")
async def live_logs(process: str = "vix_brain_log", lines: int = 50):
    """Tail any log or error file."""
    if process not in _LOG_MAP:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown log '{process}'. Available: {list(_LOG_MAP.keys())}",
        )
    path = _LOG_MAP[process]
    if not path.exists():
        return {"process": process, "lines": [], "total": 0}
    try:
        all_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        tail = all_lines[-lines:] if len(all_lines) > lines else all_lines
        return {"process": process, "lines": tail, "total": len(all_lines)}
    except Exception as e:
        return {"process": process, "lines": [f"Error reading: {e}"], "total": 0}


@app.get("/api/live/all-state")
async def all_state():
    """Comprehensive state snapshot for the dashboard — one request, all data."""
    brain = load_state(BRAIN_STATE_JSON, default={})
    regime = load_state(REGIME_JSON, default={})
    history = load_state(VIX_HISTORY_JSON, default=[])
    watchdog = load_state(WATCHDOG_JSON, default={})
    overrides = load_state(OPERATOR_OVERRIDES, default={})
    watchlist = load_state(MANUAL_WATCHLIST, default=[])
    mr_state = load_state(MR_STATE_JSON, default={})
    overnight = load_state(OVERNIGHT_STATE, default={})

    # Process scan
    running: Dict[str, dict] = {}
    targets = {
        "vix_brain":            "vix_mean_revert_brain",
        "intl_tracker":         "international_regime_tracker",
        "sniper":               "athena_sniper",
        "watchdog":             "watchdog",
        "vix_overnight_gap":    "vix_overnight_gap",
        "regime_trans_detector":"regime_transition_detector",
        "session_reporter":     "session_reporter",
        "antigravity_scanner":  "antigravity_scanner",
        "mr_screener":          "mean_reversion_screener",
    }
    for proc in psutil.process_iter(["pid", "cmdline", "status", "cpu_percent", "memory_percent"]):
        try:
            cmdline = " ".join(proc.info["cmdline"] or [])
            for label, token in targets.items():
                if token in cmdline and label not in running:
                    running[label] = {
                        "pid":     proc.info["pid"],
                        "status":  proc.info["status"],
                        "cpu_pct": round(proc.info["cpu_percent"] or 0.0, 1),
                        "mem_pct": round(proc.info["memory_percent"] or 0.0, 1),
                    }
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    # P&L summary
    trades = load_state(TRADES_JSON, default=[])
    if not isinstance(trades, list):
        trades = []
    today_str = datetime.now().strftime("%Y-%m-%d")
    today_pnl = 0.0
    total_pnl = 0.0
    for t in trades:
        pnl_val = t.get("premium_pnl", t.get("pnl", 0.0)) or 0.0
        total_pnl += float(pnl_val)
        exit_ts = t.get("exit_timestamp") or t.get("entry_timestamp")
        try:
            dt = datetime.fromtimestamp(float(exit_ts or 0))
            if dt.strftime("%Y-%m-%d") == today_str:
                today_pnl += float(pnl_val)
        except Exception:
            pass

    return {
        "brain": brain,
        "regime": regime,
        "vix_history": history[-200:] if isinstance(history, list) else [],
        "processes": running,
        "watchdog": watchdog,
        "overrides": overrides,
        "watchlist": watchlist,
        "mr_state": mr_state,
        "overnight": overnight,
        "pnl_summary": {
            "today": round(today_pnl, 4),
            "total": round(total_pnl, 4),
            "trade_count": len(trades),
        },
        "recent_trades": trades[-20:] if isinstance(trades, list) else [],
    }


class FreezeRequest(BaseModel):
    freeze: bool
    duration_hours: Optional[float] = None


@app.post("/api/operator/freeze")
async def operator_freeze(req: FreezeRequest):
    """Set or clear ATHENA_FREEZE_PARAMS."""
    # Write a marker file the brain checks
    marker = V2_ROOT / "_freeze_params.json"
    if req.freeze:
        data = {
            "frozen": True,
            "frozen_at": datetime.now().isoformat(),
            "duration_hours": req.duration_hours,
        }
        marker.write_text(json.dumps(data, indent=2))
        os.environ["ATHENA_FREEZE_PARAMS"] = "1"
        return {"status": "frozen", **data}
    else:
        if marker.exists():
            marker.unlink()
        os.environ.pop("ATHENA_FREEZE_PARAMS", None)
        return {"status": "unfrozen"}


class WatchlistRequest(BaseModel):
    symbols: list[str]


@app.post("/api/operator/watchlist")
async def operator_watchlist(req: WatchlistRequest):
    """Update manual_watchlist.json."""
    MANUAL_WATCHLIST.write_text(json.dumps(req.symbols, indent=2))
    return {"status": "ok", "symbols": req.symbols}


@app.post("/api/operator/override")
async def operator_override(params: LiveParamsRequest):
    """Update operator_overrides.json — brain picks up on next cycle."""
    current = load_state(OPERATOR_OVERRIDES, default={})
    updates = {k: v for k, v in params.model_dump().items() if v is not None}
    if not updates:
        raise HTTPException(status_code=400, detail="No overrides provided")
    current.update(updates)
    current["updated_at"] = datetime.now().isoformat()
    OPERATOR_OVERRIDES.write_text(json.dumps(current, indent=2))
    return {"status": "ok", "overrides": current}


# ─────────────────────────────────────────────────────────────────────────────
# Process control — Start / Stop / Kill / Pause / Resume
# ─────────────────────────────────────────────────────────────────────────────

PAUSE_FLAG = V2_ROOT / "_brain_paused.json"
MR_SCREENER_RECS = V2_ROOT / "screener_recommendations.jsonl"
MR_JOURNAL = V2_ROOT / "mean_reversion_journal.jsonl"

# Name → (script, token to find in psutil cmdline, extra args)
_PROC_REG: dict[str, dict] = {
    "vix_brain":       {"script": V2_ROOT / "brain" / "vix_mean_revert_brain.py",        "token": "vix_mean_revert_brain",           "args": []},
    "intl_tracker":    {"script": V2_ROOT / "brain" / "international_regime_tracker.py",  "token": "international_regime_tracker",    "args": []},
    "mr_screener":     {"script": V2_ROOT / "brain" / "mean_reversion_screener.py",       "token": "mean_reversion_screener",         "args": ["--watch"]},
    "screener_agent":  {"script": V2_ROOT / "brain" / "screener_agent.py",               "token": "screener_agent",                  "args": ["--watch"]},
    "l2_analyst":      {"script": V2_ROOT / "brain" / "l2_analyst.py",                   "token": "l2_analyst",                     "args": ["--watch"]},
    "session_reporter": {"script": V2_ROOT / "brain" / "session_reporter.py",            "token": "session_reporter",               "args": []},
    "antigravity":     {"script": V2_ROOT / "brain" / "antigravity_scanner.py",          "token": "antigravity_scanner",            "args": []},
    "watchdog":        {"script": V2_ROOT / "watchdog.py",                               "token": "watchdog",                       "args": []},
}

def _find_pids(token: str) -> list[int]:
    pids = []
    for proc in psutil.process_iter(["pid", "cmdline"]):
        try:
            if token in " ".join(proc.info["cmdline"] or []):
                pids.append(proc.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return pids


@app.get("/api/control/status")
async def control_status():
    """Live status of every named process."""
    result = {}
    for name, cfg in _PROC_REG.items():
        pids = _find_pids(cfg["token"])
        result[name] = {"running": bool(pids), "pids": pids}
    paused = PAUSE_FLAG.exists()
    return {"processes": result, "paused": paused}


@app.post("/api/control/stop/{name}")
async def control_stop(name: str):
    """Graceful SIGTERM to all PIDs matching the named process."""
    if name not in _PROC_REG:
        raise HTTPException(status_code=404, detail=f"Unknown process '{name}'")
    pids = _find_pids(_PROC_REG[name]["token"])
    killed = []
    for pid in pids:
        try:
            p = psutil.Process(pid)
            p.terminate()
            killed.append(pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return {"name": name, "action": "stop", "pids": killed}


@app.post("/api/control/kill/{name}")
async def control_kill(name: str):
    """Force-kill (SIGKILL / terminate immediately) all PIDs for named process."""
    if name not in _PROC_REG:
        raise HTTPException(status_code=404, detail=f"Unknown process '{name}'")
    pids = _find_pids(_PROC_REG[name]["token"])
    killed = []
    for pid in pids:
        try:
            p = psutil.Process(pid)
            p.kill()
            killed.append(pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return {"name": name, "action": "kill", "pids": killed}


@app.post("/api/control/start/{name}")
async def control_start(name: str, background_tasks: BackgroundTasks):
    """Start the named process (detached, logs to _<name>.log)."""
    if name not in _PROC_REG:
        raise HTTPException(status_code=404, detail=f"Unknown process '{name}'")
    cfg = _PROC_REG[name]
    script = Path(cfg["script"])
    extra_args = cfg.get("args", [])
    log_path = V2_ROOT / f"_{name}.log"

    async def _spawn():
        await asyncio.sleep(0.5)
        try:
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
            with open(log_path, "a") as lf:
                subprocess.Popen(
                    [sys.executable, str(script)] + extra_args,
                    cwd=str(script.parent),
                    stdout=lf, stderr=subprocess.STDOUT,
                    creationflags=flags,
                )
        except Exception as e:
            logger.error(f"Start {name} failed: {e}")

    background_tasks.add_task(_spawn)
    return {"name": name, "action": "start", "script": str(script), "args": extra_args}


@app.post("/api/control/pause")
async def control_pause():
    """Write pause flag — brain and agents check it each cycle."""
    PAUSE_FLAG.write_text(json.dumps({"paused_at": datetime.now().isoformat()}))
    return {"paused": True}


@app.post("/api/control/resume")
async def control_resume():
    """Clear pause flag."""
    if PAUSE_FLAG.exists():
        PAUSE_FLAG.unlink()
    return {"paused": False}


# ─────────────────────────────────────────────────────────────────────────────
# Combined closed P&L (VIX + equity MR)
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/pnl/closed")
async def pnl_closed_all():
    """
    Combined closed-trade P&L from all books.
    Only includes trades with an exit timestamp (closed positions).
    """
    records = []
    today_str = datetime.now().strftime("%Y-%m-%d")

    # VIX trades (vix_trades.json)
    vix = load_state(TRADES_JSON, default=[])
    for t in (vix if isinstance(vix, list) else []):
        if not t.get("exit_timestamp"):
            continue
        pnl = float(t.get("premium_pnl", t.get("pnl", 0.0)) or 0.0)
        try:
            dt = datetime.fromtimestamp(float(t["exit_timestamp"]))
        except Exception:
            continue
        records.append({"book": "vix", "date": dt.strftime("%Y-%m-%d"),
                         "symbol": "VIX", "pnl": pnl, "side": t.get("side", ""),
                         "exit_ts": t["exit_timestamp"]})

    # Equity MR journal (mean_reversion_journal.jsonl)
    if MR_JOURNAL.exists():
        try:
            for line in MR_JOURNAL.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                t = json.loads(line)
                if not t.get("exit_ts") and not t.get("exit_timestamp"):
                    continue
                pnl = float(t.get("pnl", t.get("realized_pnl", 0.0)) or 0.0)
                raw_ts = t.get("exit_ts") or t.get("exit_timestamp", "")
                try:
                    dt = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
                except Exception:
                    continue
                records.append({"book": "equity_mr", "date": dt.strftime("%Y-%m-%d"),
                                 "symbol": t.get("symbol", "?"), "pnl": pnl,
                                 "side": t.get("side", ""), "exit_ts": str(raw_ts)})
        except Exception as e:
            logger.warning(f"pnl_closed: MR journal error: {e}")

    records.sort(key=lambda r: r["exit_ts"])
    total = sum(r["pnl"] for r in records)
    today_pnl = sum(r["pnl"] for r in records if r["date"] == today_str)
    wins = sum(1 for r in records if r["pnl"] > 0)
    losses = sum(1 for r in records if r["pnl"] < 0)

    return {
        "trades": records[-200:],
        "total_pnl": round(total, 4),
        "today_pnl": round(today_pnl, 4),
        "trade_count": len(records),
        "wins": wins,
        "losses": losses,
        "win_rate": round(wins / max(wins + losses, 1), 4),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Withdraw — returns broker-specific portal URLs (auth happens in browser)
# ─────────────────────────────────────────────────────────────────────────────

_WITHDRAW_URLS = {
    "ibkr":   "https://www.interactivebrokers.com/en/index.php?f=4977",
    "public": "https://public.com/settings/transfers",
}


@app.get("/api/withdraw/{broker}")
async def withdraw_url(broker: str):
    """Return the withdrawal portal URL for a broker."""
    url = _WITHDRAW_URLS.get(broker.lower())
    if not url:
        raise HTTPException(status_code=404, detail=f"Unknown broker '{broker}'. Options: {list(_WITHDRAW_URLS)}")
    return {"broker": broker, "url": url, "note": "Opens in browser — complete 2FA there"}


# ─────────────────────────────────────────────────────────────────────────────
# Static dashboard — serving BRAIN_STATUS.html from this origin is what makes
# its relative fetch()es for the state JSONs work at all (file:// blocks them).
# Mounted last so it cannot shadow the /api routes above.
# ─────────────────────────────────────────────────────────────────────────────

app.mount("/ui", StaticFiles(directory=str(V2_ROOT), html=True), name="ui")



# ─────────────────────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("live_api:app", host="0.0.0.0", port=8001, reload=True, app_dir=str(Path(__file__).parent))
