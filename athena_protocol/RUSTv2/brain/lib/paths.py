"""
lib/paths.py — canonical path constants for the Athena RUSTv2 runtime.

Every brain module used to compute these independently:
    _HERE = Path(__file__).resolve().parent
    PROJECT_ROOT = _HERE.parent
    RUST_ROOT = PROJECT_ROOT.parent

Now they import from here instead.  Env-var overrides are respected where
they already existed in the codebase (e.g. ATHENA_TRADES_LOG).
"""

from __future__ import annotations

import os
from pathlib import Path

# ── Directory anchors ────────────────────────────────────────────────────────

# brain/lib/ → brain/ → RUSTv2/
BRAIN_DIR: Path = Path(__file__).resolve().parent.parent
RUST_ROOT: Path = BRAIN_DIR.parent

REPORTS_DIR: Path  = RUST_ROOT / "reports"
SCHOOL_DIR: Path   = RUST_ROOT / "School"
TAPE_DIR: Path     = SCHOOL_DIR / "tape"
API_DIR: Path      = RUST_ROOT / "api"

# ── State files (ephemeral, _*-prefixed, overwritten in place) ───────────────

VIX_BRAIN_STATE: Path     = RUST_ROOT / "_vix_brain_state.json"
VIX_BB_HISTORY: Path      = RUST_ROOT / "_vix_bb_history.json"
WATCHDOG_STATE: Path      = RUST_ROOT / "_watchdog_state.json"
ANTIGRAVITY_STATE: Path   = RUST_ROOT / "_antigravity_state.json"
MR_LIVE_STATE: Path       = RUST_ROOT / "_mean_reversion_live_state.json"
MR_STATE: Path            = RUST_ROOT / "_mean_reversion_state.json"
SPREAD_CAPTURE_STATE: Path = RUST_ROOT / "_spread_capture_state.json"
VIX_BRAIN_PID: Path       = RUST_ROOT / "_vix_brain.pid"
WATCHDOG_PID: Path        = RUST_ROOT / "_watchdog.pid"
DYNAMIC_UNIVERSE: Path    = RUST_ROOT / "_dynamic_universe.json"
DYNAMIC_UNIVERSE_ERR: Path = RUST_ROOT / "_dynamic_universe.err"
VIX_OVERNIGHT_STATE: Path = RUST_ROOT / "_vix_overnight_state.json"
VIX_PLAYBOOK_STATE: Path  = RUST_ROOT / "_vix_playbook_state.json"
VIX_BRAIN_STATE_JSON: Path = RUST_ROOT / "_vix_brain_state.json"
BB_WATCH_STATE: Path      = RUST_ROOT / "_bb_watch_state.json"
FILL_QUALITY: Path        = RUST_ROOT / "_fill_quality.json"

# ── Journals (append-only JSONL, each book owns its own file) ────────────────

VIX_TRADES: Path = Path(os.getenv(
    "ATHENA_TRADES_LOG",
    str(RUST_ROOT / "vix_trades.json"),
))
MR_JOURNAL: Path        = RUST_ROOT / "mean_reversion_journal.jsonl"
MR_TRIGGERS: Path       = RUST_ROOT / "mean_reversion_triggers.jsonl"
SPREAD_JOURNAL: Path    = RUST_ROOT / "spread_capture_journal.jsonl"
UNIVERSE_JOURNAL: Path  = RUST_ROOT / "universe_selection.jsonl"
VIX_PLAYBOOK_SIGNALS: Path = RUST_ROOT / "vix_playbook_signals.jsonl"
MR_OUTCOMES: Path       = RUST_ROOT / "mean_reversion_outcomes.json"
MR_HORIZON: Path        = RUST_ROOT / "mean_reversion_horizon.json"

# ── Config files (operator-managed, read by modules) ─────────────────────────

OPERATOR_OVERRIDES: Path  = RUST_ROOT / "operator_overrides.json"
MANUAL_WATCHLIST: Path    = RUST_ROOT / "manual_watchlist.json"
WARROOM: Path             = RUST_ROOT / "warroom.json"
INTL_REGIME_PROFILE: Path = RUST_ROOT / "intl_regime_profile.json"
ACCOUNT_PERMISSIONS: Path = RUST_ROOT / "account_permissions.json"
LEARNED_PARAMS: Path      = BRAIN_DIR / "learned_params.json"

# ── Log/error files ──────────────────────────────────────────────────────────

VIX_BRAIN_LOG: Path       = RUST_ROOT / "_vix_brain.log"
VIX_BRAIN_ERR: Path       = RUST_ROOT / "_vix_brain.err"
INTL_TRACKER_ERR: Path    = RUST_ROOT / "_intl_tracker.err"
OVERNIGHT_GAP_LOG: Path   = RUST_ROOT / "_overnight_gap.log"
OVERNIGHT_GAP_ERR: Path   = RUST_ROOT / "_overnight_gap.err"
WATCHDOG_LOG: Path        = RUST_ROOT / "_watchdog.log"
WATCHDOG_ERR: Path        = RUST_ROOT / "_watchdog.err"
MR_SCREENER_LOG: Path     = RUST_ROOT / "_mr_screener.log"
MR_SCREENER_ERR: Path     = RUST_ROOT / "_mr_screener.err"
SNIPER_LOG: Path          = RUST_ROOT / "_sniper.log"
SNIPER_ERR: Path          = RUST_ROOT / "_sniper.err"
REGIME_TRANS_ERR: Path    = RUST_ROOT / "_regime_trans.err"
SESSION_REPORTER_LOG: Path = RUST_ROOT / "_session_reporter.log"
ANTIGRAVITY_LOG: Path     = RUST_ROOT / "_antigravity.log"
ANTIGRAVITY_ERR: Path     = RUST_ROOT / "_antigravity.err"
ATHENA_LEARN_LOG: Path    = RUST_ROOT / "_athena_learn.log"

# ── .env location (same resolution order as watchdog.py) ─────────────────────

_ENV_CANDIDATES = [
    RUST_ROOT / ".env",                         # RUSTv2/.env  (primary)
    RUST_ROOT.parent.parent / ".env",           # RUSTv1/.env  (fallback)
]
ENV_PATH: Path = next((c for c in _ENV_CANDIDATES if c.exists()), RUST_ROOT / ".env")
