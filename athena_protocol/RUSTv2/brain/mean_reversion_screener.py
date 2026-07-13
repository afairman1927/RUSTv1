"""
Mean-Reversion Screener -- sector ETFs + mid-caps, READ-ONLY.
=============================================================
Ranks a universe of sector ETFs and liquid mid-caps by how often they
mean-revert, how reliably, and -- critically -- whether the move survives
transaction costs (the VIX lesson: gross edge is meaningless, net edge
is the only edge).

Strictly read-only:
  - NO IB connection, NO orders, NO UDP signals to the sniper.
  - Data comes from the Yahoo chart endpoint (same pattern as
    regional_vol_fetcher.py). Runs fine with IB Gateway down.
  - Only writes its own journal/report files; existing journaling is
    untouched (this is additive).

Per-symbol metrics (daily bars, default 2y):
  - Reversion events: |z20| crosses beyond entry threshold, resolved when
    z crosses back through 0 (success) or after a timeout (failure).
  - reversion frequency /yr, hit rate, median bars-to-revert
  - AR(1)/OU half-life of the deviation from the 20d mean  (the WHEN)
  - Hurst exponent of log price                            (mean-reverting < 0.5)
  - avg gross move per event                               (the WHERE: target = 20d SMA)
  - Corwin-Schultz spread estimate + commission model      (the COST)
  - NET expectancy per event and per year                  (the actual edge)

Live detection (the AS-IT-HAPPENS part):
  - one-shot scan tags every symbol NEUTRAL / STRETCHED / TRIGGER using the
    live price against yesterday's closed bands
  - --watch loops during the session, journaling every state transition to
    mean_reversion_triggers.jsonl with a forecast block:
        target price (20d SMA), expected move %, net-after-cost move %,
        expected bars-to-revert (median + half-life), NO-GO flag when
        cost > edge.

Outputs (all additive, none replace existing journaling):
  - RUSTv2/mean_reversion_journal.jsonl    one line per scan run
  - RUSTv2/mean_reversion_triggers.jsonl   one line per watch-mode transition
  - RUSTv2/reports/SCREENER/{YYYY-MM}/{W##}/{date}_SCREENER.json
        full snapshot, same layout convention as session_reporter.py

Usage:
    python mean_reversion_screener.py                  # one-shot scan + report
    python mean_reversion_screener.py --json           # machine-readable
    python mean_reversion_screener.py --watch          # live trigger loop
    python mean_reversion_screener.py --self-test      # offline validation (no network)
    python mean_reversion_screener.py --from-scanner ..\\..\\brain\\premarket_candidates.json
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, date, timezone
from pathlib import Path
from typing import Dict, List, Optional
import zoneinfo

import numpy as np

# ---------------------------------------------------------------------------
# Paths (same conventions as session_reporter.py)
# ---------------------------------------------------------------------------
_HERE        = Path(__file__).resolve().parent
RUST_ROOT    = _HERE.parent                                # .../RUSTv2/
REPORTS_DIR  = RUST_ROOT / "reports" / "SCREENER"
JOURNAL_FILE = RUST_ROOT / "mean_reversion_journal.jsonl"
TRIGGER_FILE = RUST_ROOT / "mean_reversion_triggers.jsonl"
SNAPSHOT_FILE = RUST_ROOT / "_mean_reversion_state.json"   # matches _*_state.json gitignore pattern
BRAIN_STATE  = RUST_ROOT / "_vix_brain_state.json"         # read-only regime tag source

ET = zoneinfo.ZoneInfo("America/New_York")

# ---------------------------------------------------------------------------
# Universe
# ---------------------------------------------------------------------------
# SPDR sector ETFs (all 1x -- leveraged ETFs are a hard NO per account perms).
SECTOR_ETFS = {
    "XLK":  "technology",
    "XLF":  "financial-services",
    "XLE":  "energy",
    "XLV":  "healthcare",
    "XLY":  "consumer-cyclical",
    "XLP":  "consumer-defensive",
    "XLI":  "industrials",
    "XLU":  "utilities",
    "XLB":  "basic-materials",
    "XLRE": "real-estate",
    "XLC":  "communication-services",
}

# Mid-cap tape benchmarks (1x index ETFs).
MIDCAP_BENCHMARKS = {"MDY": "midcap-benchmark", "IJH": "midcap-benchmark"}

# Curated liquid mid-caps (~$2-15B), grouped by mega-sector. Index membership
# churns; this list is intent ("liquid mid-cap-ish"), not gospel. Symbols that
# fail to fetch are skipped silently. Extend via --universe or --from-scanner.
MIDCAPS = {
    "technology":             ["LSCC", "QLYS", "MKSI", "NOVT", "POWI", "SMTC",
                               "CGNX", "ONTO", "ITRI", "CRUS"],
    "healthcare":             ["LNTH", "ITGR", "GKOS", "HAE", "NEOG", "AMPH",
                               "HALO", "PBH"],
    "financial-services":     ["GBCI", "ONB", "WAL", "HOMB", "CADE", "VLY",
                               "JXN", "RLI"],
    "industrials":            ["MLI", "AIT", "WTS", "FLS", "MIDD", "KBR",
                               "TTEK", "EXPO"],
    "consumer-cyclical":      ["FIVE", "OLLI", "CROX", "BOOT", "THO", "COLM",
                               "LAD"],
    "consumer-defensive":     ["LANC", "FLO", "PPC", "CALM"],
    "energy":                 ["CHRD", "MTDR", "PR", "NOG", "CRC"],
    "basic-materials":        ["CMC", "WOR", "SON", "RGLD"],
    "utilities":              ["OGE", "NJR", "POR", "SWX", "IDA"],
    "real-estate":            ["STAG", "TRNO", "FR", "EPRT"],
    "communication-services": ["NYT", "CARG", "ZD", "IAC"],
}

# Hard exclusion list for --from-scanner merges: leveraged/inverse products
# are outside account permissions (and poison mean-reversion stats anyway).
LEVERAGED_BLACKLIST = {
    "TQQQ", "SQQQ", "SOXL", "SOXS", "UVXY", "SVXY", "UVIX", "SVIX",
    "SPXU", "SPXL", "UPRO", "SDS", "SSO", "QLD", "QID", "TNA", "TZA",
    "UWM", "TWM", "LABU", "LABD", "JNUG", "JDST", "NUGT", "DUST",
    "ZSL", "AGQ", "NAIL", "DRN", "DRV", "FAS", "FAZ", "TECL", "TECS",
    "YINN", "YANG", "BOIL", "KOLD", "UCO", "SCO", "ERX", "ERY",
    "TMF", "TMV", "TBT", "UBT", "VIXY", "VXX",
}

# ---------------------------------------------------------------------------
# Parameters (defaults; all overridable from the CLI)
# ---------------------------------------------------------------------------
Z_WINDOW        = 20      # SMA / band window (bars)
Z_ENTRY         = 2.0     # |z| that starts a reversion event
EVENT_TIMEOUT   = 15      # bars before an unresolved event counts as a fail
SPREAD_WINDOW   = 60      # bars of Corwin-Schultz averaging
COMMISSION_PS   = 0.0035  # IBKR tiered, $/share, charged each side
SLIPPAGE_BPS    = 2.0     # extra bps per side beyond half-spread
MIN_DOLLAR_VOL  = 20e6    # 20d avg dollar volume floor for rankability
HISTORY_RANGE   = "2y"
TRIGGER_PULLBACK_STD = 0.25   # reversal confirmation: price back toward mean
                              # by this many stds off the extreme
Z_RESET         = 0.5     # |z| below this returns watch state to NEUTRAL

HTTP_TIMEOUT    = 8
FETCH_PACE_SEC  = 0.15    # politeness gap between Yahoo requests


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------
@dataclass
class Bars:
    symbol: str
    ts:    np.ndarray   # unix seconds
    open:  np.ndarray
    high:  np.ndarray
    low:   np.ndarray
    close: np.ndarray
    vol:   np.ndarray
    live_price: Optional[float] = None   # regularMarketPrice from meta, if any


@dataclass
class SymbolStats:
    symbol: str
    sector: str
    kind: str                       # "sector-etf" | "midcap" | "benchmark" | "scanner" | "custom"
    last_price: float = 0.0
    dollar_vol_20d: float = 0.0
    liquid: bool = False

    # reversion behavior
    events: int = 0
    open_event: bool = False        # a stretch is in progress right now
    freq_per_year: float = 0.0
    hit_rate: float = 0.0
    median_bars_to_revert: float = 0.0
    half_life_bars: float = 0.0
    hurst: float = 0.5

    # economics (all in % of price, round-trip aware)
    avg_gross_move_pct: float = 0.0     # mean signed move across ALL completed events
    avg_win_pct: float = 0.0
    avg_loss_pct: float = 0.0
    spread_pct: float = 0.0             # Corwin-Schultz effective spread estimate
    cost_round_trip_pct: float = 0.0
    net_edge_per_event_pct: float = 0.0
    net_edge_per_year_pct: float = 0.0
    tradeable: bool = False             # net edge > 0 after costs & sanity gates

    # live status
    z_now: float = 0.0
    rsi2: float = 50.0
    status: str = "NEUTRAL"             # NEUTRAL | STRETCHED | TRIGGER
    side: str = ""                      # LONG (fade weakness) | SHORT (fade strength)
    target_price: float = 0.0           # 20d SMA (the WHERE)
    expected_move_pct: float = 0.0      # live price -> target
    net_expected_move_pct: float = 0.0  # after round-trip cost (the VIX lesson)
    expected_revert_bars: float = 0.0   # median historical bars (the WHEN)
    no_go: bool = False                 # cost >= edge -> do not touch
    error: str = ""


# ---------------------------------------------------------------------------
# Data fetch (Yahoo chart endpoint -- same approach as regional_vol_fetcher)
# ---------------------------------------------------------------------------
def fetch_daily(symbol: str, range_: str = HISTORY_RANGE) -> Optional[Bars]:
    import requests
    from urllib.parse import quote
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol)}"
           f"?interval=1d&range={range_}")
    try:
        r = requests.get(url, timeout=HTTP_TIMEOUT,
                         headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200:
            return None
        result = r.json().get("chart", {}).get("result")
        if not result:
            return None
        res = result[0]
        meta = res.get("meta", {})
        q = res.get("indicators", {}).get("quote", [{}])[0]
        ts = res.get("timestamp") or []
        o, h, l, c, v = (q.get(k) or [] for k in ("open", "high", "low", "close", "volume"))
        rows = [(t_, o_, h_, l_, c_, v_)
                for t_, o_, h_, l_, c_, v_ in zip(ts, o, h, l, c, v)
                if None not in (o_, h_, l_, c_) and c_ > 0 and h_ >= l_ > 0]
        if len(rows) < Z_WINDOW * 3:
            return None
        arr = list(zip(*rows))
        live = meta.get("regularMarketPrice")
        return Bars(
            symbol=symbol,
            ts=np.asarray(arr[0], dtype=np.int64),
            open=np.asarray(arr[1], dtype=np.float64),
            high=np.asarray(arr[2], dtype=np.float64),
            low=np.asarray(arr[3], dtype=np.float64),
            close=np.asarray(arr[4], dtype=np.float64),
            vol=np.asarray([x if x else 0 for x in arr[5]], dtype=np.float64),
            live_price=float(live) if live and live > 0 else None,
        )
    except Exception:
        return None


def fetch_live_price(symbol: str) -> Optional[float]:
    """Cheap poll: 1d chart, just for meta.regularMarketPrice."""
    b = fetch_daily(symbol, range_="1mo")
    if b is None:
        return None
    return b.live_price if b.live_price else float(b.close[-1])


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------
def rolling_mean_std(x: np.ndarray, w: int) -> tuple[np.ndarray, np.ndarray]:
    """Trailing mean/std (ddof=0), NaN until the window fills."""
    n = len(x)
    mean = np.full(n, np.nan)
    std = np.full(n, np.nan)
    if n < w:
        return mean, std
    csum = np.cumsum(np.insert(x, 0, 0.0))
    csq = np.cumsum(np.insert(x * x, 0, 0.0))
    for i in range(w - 1, n):
        s = csum[i + 1] - csum[i + 1 - w]
        sq = csq[i + 1] - csq[i + 1 - w]
        m = s / w
        var = max(sq / w - m * m, 0.0)
        mean[i] = m
        std[i] = math.sqrt(var)
    return mean, std


def zscore_series(close: np.ndarray, w: int = Z_WINDOW) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    mean, std = rolling_mean_std(close, w)
    with np.errstate(invalid="ignore", divide="ignore"):
        z = (close - mean) / std
    z[~np.isfinite(z)] = np.nan
    return z, mean, std


def half_life(close: np.ndarray, w: int = Z_WINDOW) -> float:
    """OU half-life (bars) of the deviation from the w-bar SMA via AR(1)."""
    mean, _ = rolling_mean_std(close, w)
    d = close - mean
    d = d[~np.isnan(d)]
    if len(d) < 40:
        return float("inf")
    d_lag, d_delta = d[:-1], np.diff(d)
    var = np.var(d_lag)
    if var <= 0:
        return float("inf")
    lam = float(np.cov(d_lag, d_delta)[0, 1] / var)
    phi = 1.0 + lam
    if not (0.0 < phi < 1.0):
        return float("inf")
    return -math.log(2.0) / math.log(phi)


def hurst_exponent(close: np.ndarray, max_lag: int = 20) -> float:
    """Aggregated-variance Hurst on log prices. < 0.5 = mean-reverting."""
    logp = np.log(close)
    lags = range(2, max_lag + 1)
    tau = []
    for lag in lags:
        diff = logp[lag:] - logp[:-lag]
        s = np.std(diff)
        tau.append(s if s > 0 else 1e-12)
    slope = np.polyfit(np.log(list(lags)), np.log(tau), 1)[0]
    return float(slope)


def corwin_schultz_spread(high: np.ndarray, low: np.ndarray, close: np.ndarray,
                          window: int = SPREAD_WINDOW) -> float:
    """Effective bid-ask spread (fraction of price) from daily high/low
    ranges, Corwin & Schultz (2012), with the standard overnight-gap
    adjustment. This is the read-only stand-in for live quotes: it prices
    the VIX lesson into every name without touching IB."""
    n = len(close)
    if n < 3:
        return 0.0
    h, l = high.copy(), low.copy()
    # shift day-t range by the overnight gap vs prior close
    for t in range(1, n):
        if l[t] > close[t - 1]:            # gap up
            g = l[t] - close[t - 1]
            h[t] -= g; l[t] -= g
        elif h[t] < close[t - 1]:          # gap down
            g = h[t] - close[t - 1]
            h[t] -= g; l[t] -= g
    const = 3.0 - 2.0 * math.sqrt(2.0)
    spreads = []
    start = max(1, n - window)
    for t in range(start, n):
        if l[t] <= 0 or l[t - 1] <= 0:
            continue
        b = math.log(h[t - 1] / l[t - 1]) ** 2 + math.log(h[t] / l[t]) ** 2
        g2 = math.log(max(h[t - 1], h[t]) / min(l[t - 1], l[t])) ** 2
        alpha = (math.sqrt(2 * b) - math.sqrt(b)) / const - math.sqrt(g2 / const)
        s = 2.0 * (math.exp(alpha) - 1.0) / (1.0 + math.exp(alpha))
        spreads.append(max(s, 0.0))
    return float(np.mean(spreads)) if spreads else 0.0


def rsi(close: np.ndarray, period: int = 2) -> float:
    if len(close) < period + 1:
        return 50.0
    delta = np.diff(close[-(period * 6 + 1):])
    gains = np.where(delta > 0, delta, 0.0)
    losses = np.where(delta < 0, -delta, 0.0)
    avg_g, avg_l = np.mean(gains[:period]), np.mean(losses[:period])
    for g, ls in zip(gains[period:], losses[period:]):
        avg_g = (avg_g * (period - 1) + g) / period
        avg_l = (avg_l * (period - 1) + ls) / period
    if avg_l == 0:
        return 100.0
    return float(100.0 - 100.0 / (1.0 + avg_g / avg_l))


@dataclass
class ReversionEvent:
    start_idx: int
    side: int              # +1 long (fade a low stretch), -1 short (fade a high stretch)
    reverted: bool
    bars: int
    move_pct: float        # signed in trade direction


def extract_events(z: np.ndarray, close: np.ndarray,
                   z_entry: float = Z_ENTRY,
                   timeout: int = EVENT_TIMEOUT) -> tuple[List[ReversionEvent], bool]:
    """Walk the z-score series and record every excursion beyond the entry
    band, resolved either by a cross back through the mean (success) or by
    timeout (failure). Returns (completed events, open_event_now)."""
    events: List[ReversionEvent] = []
    open_now = False
    n = len(z)
    i = Z_WINDOW
    while i < n:
        zi = z[i]
        zprev = z[i - 1]
        if (np.isnan(zi) or np.isnan(zprev)
                or abs(zi) < z_entry or abs(zprev) >= z_entry):
            i += 1
            continue
        side = -1 if zi > 0 else 1          # fade the stretch
        entry_px = close[i]
        reverted, bars, exit_px = False, timeout, None
        for j in range(i + 1, min(i + 1 + timeout, n)):
            zj = z[j]
            if np.isnan(zj):
                continue
            if (side == 1 and zj >= 0) or (side == -1 and zj <= 0):
                reverted, bars, exit_px = True, j - i, close[j]
                break
        if exit_px is None:
            end = min(i + timeout, n - 1)
            if end == n - 1 and n - 1 - i < timeout:
                open_now = True             # still unresolved -> live stretch
                i += 1
                continue
            exit_px = close[end]
            bars = end - i
        move = side * (exit_px - entry_px) / entry_px * 100.0
        events.append(ReversionEvent(i, side, reverted, bars, move))
        i += max(bars, 1)
    return events, open_now


# ---------------------------------------------------------------------------
# Cost model  (the VIX lesson, formalized)
# ---------------------------------------------------------------------------
def round_trip_cost_pct(price: float, spread_frac: float,
                        commission_ps: float = COMMISSION_PS,
                        slippage_bps: float = SLIPPAGE_BPS) -> float:
    """Full round-trip cost in % of price:
       one full spread (half paid on each side) + commissions both ways +
       slippage buffer both ways."""
    if price <= 0:
        return 0.0
    spread = spread_frac * 100.0
    commission = (commission_ps / price) * 2.0 * 100.0
    slip = slippage_bps / 100.0 * 2.0
    return spread + commission + slip


# ---------------------------------------------------------------------------
# Per-symbol analysis
# ---------------------------------------------------------------------------
def analyze_symbol(bars: Bars, sector: str, kind: str,
                   z_entry: float = Z_ENTRY,
                   timeout: int = EVENT_TIMEOUT) -> SymbolStats:
    s = SymbolStats(symbol=bars.symbol, sector=sector, kind=kind)
    close = bars.close
    s.last_price = float(bars.live_price or close[-1])

    dv = close[-Z_WINDOW:] * bars.vol[-Z_WINDOW:]
    s.dollar_vol_20d = float(np.mean(dv))
    s.liquid = s.dollar_vol_20d >= MIN_DOLLAR_VOL

    z, mean, std = zscore_series(close)
    events, open_now = extract_events(z, close, z_entry, timeout)
    s.events = len(events)
    s.open_event = open_now

    years = max((bars.ts[-1] - bars.ts[0]) / (365.25 * 86400.0), 1e-6)
    s.freq_per_year = round(len(events) / years, 2)

    if events:
        wins = [e for e in events if e.reverted]
        s.hit_rate = round(len(wins) / len(events), 3)
        s.median_bars_to_revert = float(np.median([e.bars for e in wins])) if wins else float(timeout)
        moves = [e.move_pct for e in events]
        s.avg_gross_move_pct = round(float(np.mean(moves)), 3)
        s.avg_win_pct = round(float(np.mean([e.move_pct for e in wins])), 3) if wins else 0.0
        fails = [e.move_pct for e in events if not e.reverted]
        s.avg_loss_pct = round(float(np.mean(fails)), 3) if fails else 0.0

    hl = half_life(close)
    s.half_life_bars = round(hl, 2) if math.isfinite(hl) else -1.0
    s.hurst = round(hurst_exponent(close), 3)

    s.spread_pct = round(corwin_schultz_spread(bars.high, bars.low, close) * 100.0, 4)
    s.cost_round_trip_pct = round(round_trip_cost_pct(s.last_price, s.spread_pct / 100.0), 4)

    # net expectancy: mean move over ALL events (wins and fails) minus the
    # full round trip. Gross-looks-great / net-is-zero names die right here.
    if events:
        s.net_edge_per_event_pct = round(s.avg_gross_move_pct - s.cost_round_trip_pct, 3)
        s.net_edge_per_year_pct = round(s.net_edge_per_event_pct * s.freq_per_year, 2)

    s.tradeable = bool(
        s.liquid
        and s.events >= 6
        and s.hit_rate >= 0.55
        and s.net_edge_per_event_pct > 0
        and 0 < s.half_life_bars <= 12
    )

    # ---- live status ------------------------------------------------------
    m20, sd20 = mean[-1], std[-1]
    if np.isfinite(m20) and sd20 and sd20 > 0:
        s.z_now = round((s.last_price - m20) / sd20, 2)
        s.target_price = round(float(m20), 2)
        s.expected_move_pct = round((m20 - s.last_price) / s.last_price * 100.0, 3)
    s.rsi2 = round(rsi(close, 2), 1)

    if abs(s.z_now) >= z_entry:
        s.status = "STRETCHED"
        s.side = "LONG" if s.z_now < 0 else "SHORT"
        # reversal confirmation off the daily extreme
        extreme = float(np.min(bars.low[-3:])) if s.side == "LONG" else float(np.max(bars.high[-3:]))
        pullback = (s.last_price - extreme) if s.side == "LONG" else (extreme - s.last_price)
        if pullback >= TRIGGER_PULLBACK_STD * sd20:
            s.status = "TRIGGER"
    magnitude = abs(s.expected_move_pct)
    s.net_expected_move_pct = round(magnitude - s.cost_round_trip_pct, 3) if magnitude else 0.0
    s.expected_revert_bars = s.median_bars_to_revert or (s.half_life_bars if s.half_life_bars > 0 else 0.0)
    s.no_go = bool(s.status != "NEUTRAL" and s.net_expected_move_pct <= 0)
    return s


def composite_score(s: SymbolStats) -> float:
    """Rank key: net annual edge, zeroed for names that fail the gates."""
    if not s.liquid or s.events < 6:
        return -999.0
    return s.net_edge_per_year_pct


# ---------------------------------------------------------------------------
# Universe assembly
# ---------------------------------------------------------------------------
def build_universe(universe_file: Optional[str] = None,
                   scanner_file: Optional[str] = None) -> Dict[str, tuple[str, str]]:
    """symbol -> (sector, kind)"""
    uni: Dict[str, tuple[str, str]] = {}
    for sym, sec in SECTOR_ETFS.items():
        uni[sym] = (sec, "sector-etf")
    for sym, sec in MIDCAP_BENCHMARKS.items():
        uni[sym] = (sec, "benchmark")
    for sec, syms in MIDCAPS.items():
        for sym in syms:
            uni.setdefault(sym, (sec, "midcap"))

    if universe_file:
        try:
            extra = json.loads(Path(universe_file).read_text(encoding="utf-8"))
            # accepts {"SYM": "sector", ...} or ["SYM", ...]
            items = extra.items() if isinstance(extra, dict) else ((s, "custom") for s in extra)
            for sym, sec in items:
                sym = sym.upper().strip()
                if sym and sym not in LEVERAGED_BLACKLIST:
                    uni.setdefault(sym, (sec, "custom"))
        except Exception as e:
            print(f"[SCREENER] --universe load failed: {e}", file=sys.stderr)

    if scanner_file:
        uni.update(load_scanner_symbols(scanner_file))
    return uni


def load_scanner_symbols(path: str) -> Dict[str, tuple[str, str]]:
    """Merge symbols from existing scanner output. Understands both the
    premarket_candidates.json shape and sector_volatility_screener --json.
    Leveraged products are dropped hard (account constraint)."""
    out: Dict[str, tuple[str, str]] = {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as e:
        print(f"[SCREENER] --from-scanner load failed: {e}", file=sys.stderr)
        return out
    cands = data.get("candidates", []) if isinstance(data, dict) else []
    for c in cands:
        sym = str(c.get("symbol", "")).upper().strip()
        if not sym or sym in LEVERAGED_BLACKLIST:
            continue
        if c.get("is_leveraged_etf"):
            continue
        lev = str(c.get("leverage", "1x")).lower()
        if lev not in ("", "1x", "none"):
            continue
        sector = c.get("sector_key") or c.get("sector_name") or "scanner"
        out[sym] = (str(sector).lower(), "scanner")
    if out:
        print(f"[SCREENER] merged {len(out)} symbols from scanner output "
              f"(leveraged products excluded).", file=sys.stderr)
    return out


# ---------------------------------------------------------------------------
# Regime tag (read-only peek at the live brain's state mirror)
# ---------------------------------------------------------------------------
def read_regime() -> dict:
    try:
        st = json.loads(BRAIN_STATE.read_text(encoding="utf-8"))
        return {
            "regime":      st.get("regime"),
            "intl_regime": st.get("intl_regime"),
            "vix":         st.get("vix"),
            "z_score":     st.get("z_score"),
        }
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# Journaling (additive -- never touches vix_trades.json / existing reports)
# ---------------------------------------------------------------------------
def _append_jsonl(path: Path, obj: dict) -> None:
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, default=str) + "\n")
    except Exception as e:
        print(f"[SCREENER] journal write failed ({path.name}): {e}", file=sys.stderr)


def _report_path(d: date) -> Path:
    return (REPORTS_DIR / d.strftime("%Y-%m") / f"W{d.isocalendar().week:02d}"
            / f"{d.isoformat()}_SCREENER.json")


def write_outputs(ranked: List[SymbolStats], regime: dict, args) -> None:
    now = datetime.now(timezone.utc)
    snapshot = {
        "schema": "athena_mr_screener_v1",
        "generated_at": now.isoformat(),
        "regime": regime,
        "settings": {
            "z_entry": args.z_entry, "timeout_bars": args.timeout,
            "min_dollar_vol": args.min_dollar_vol,
            "commission_per_share": COMMISSION_PS,
            "slippage_bps_per_side": SLIPPAGE_BPS,
        },
        "symbol_count": len(ranked),
        "rankings": [asdict(s) for s in ranked],
    }
    # 1) latest-state mirror (underscore prefix -> gitignored, like _vix_brain_state)
    try:
        SNAPSHOT_FILE.write_text(json.dumps(snapshot, indent=2, default=str),
                                 encoding="utf-8")
    except Exception as e:
        print(f"[SCREENER] snapshot write failed: {e}", file=sys.stderr)
    # 2) dated report, session_reporter path convention
    path = _report_path(datetime.now(ET).date())
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(snapshot, indent=2, default=str), encoding="utf-8")
        print(f"[SCREENER] report -> {path}")
    except Exception as e:
        print(f"[SCREENER] report write failed: {e}", file=sys.stderr)
    # 3) journal line (compact: top names + live states only)
    _append_jsonl(JOURNAL_FILE, {
        "ts": now.isoformat(),
        "regime": regime,
        "universe": len(ranked),
        "tradeable": [s.symbol for s in ranked if s.tradeable],
        "stretched": [{"symbol": s.symbol, "z": s.z_now, "side": s.side,
                       "status": s.status, "net_expected_move_pct": s.net_expected_move_pct,
                       "no_go": s.no_go}
                      for s in ranked if s.status != "NEUTRAL"],
        "top10": [{"symbol": s.symbol, "net_yr": s.net_edge_per_year_pct,
                   "freq": s.freq_per_year, "hit": s.hit_rate}
                  for s in ranked[:10]],
    })


# ---------------------------------------------------------------------------
# Console report
# ---------------------------------------------------------------------------
def print_table(ranked: List[SymbolStats], top: int, regime: dict) -> None:
    if regime:
        print(f"[SCREENER] brain regime: {regime.get('regime')} | "
              f"intl: {regime.get('intl_regime')} | vix: {regime.get('vix')}")
    hdr = (f"{'#':>3} {'SYM':>6} {'KIND':<10} {'SECTOR':<22} {'FRQ/YR':>6} "
           f"{'HIT%':>5} {'MED-D':>5} {'HL':>5} {'HURST':>5} {'GROSS%':>7} "
           f"{'COST%':>6} {'NET/EV%':>7} {'NET/YR%':>7} {'Z-NOW':>6} {'STATUS':<9}")
    print(hdr)
    print("-" * len(hdr))
    shown = 0
    for i, s in enumerate(ranked, 1):
        if shown >= top:
            break
        if s.error:
            continue
        shown += 1
        flag = " NO-GO" if s.no_go else ""
        hl = f"{s.half_life_bars:.1f}" if s.half_life_bars > 0 else "  -"
        print(f"{i:>3} {s.symbol:>6} {s.kind:<10} {s.sector:<22} "
              f"{s.freq_per_year:>6.1f} {s.hit_rate * 100:>5.0f} "
              f"{s.median_bars_to_revert:>5.1f} {hl:>5} {s.hurst:>5.2f} "
              f"{s.avg_gross_move_pct:>7.2f} {s.cost_round_trip_pct:>6.3f} "
              f"{s.net_edge_per_event_pct:>7.2f} {s.net_edge_per_year_pct:>7.1f} "
              f"{s.z_now:>6.2f} {s.status:<9}{flag}")
    live = [s for s in ranked if s.status != "NEUTRAL"]
    if live:
        print()
        print("[SCREENER] LIVE stretches right now:")
        for s in sorted(live, key=lambda x: abs(x.z_now), reverse=True):
            go = "NO-GO (cost >= edge)" if s.no_go else "net edge OK"
            print(f"  {s.symbol:>6} {s.status:<9} {s.side:<5} z={s.z_now:+.2f} "
                  f"px={s.last_price:.2f} target={s.target_price:.2f} "
                  f"move={s.expected_move_pct:+.2f}% net={s.net_expected_move_pct:+.2f}% "
                  f"~{s.expected_revert_bars:.0f} bars | {go}")


# ---------------------------------------------------------------------------
# Scan driver
# ---------------------------------------------------------------------------
def run_scan(args) -> List[SymbolStats]:
    uni = build_universe(args.universe, args.from_scanner)
    if args.symbols:
        keep = {s.upper().strip() for s in args.symbols.split(",")}
        uni = {k: v for k, v in uni.items() if k in keep}
        for sym in keep - set(uni):
            if sym not in LEVERAGED_BLACKLIST:
                uni[sym] = ("custom", "custom")
    print(f"[SCREENER] scanning {len(uni)} symbols (read-only, no IB)...",
          file=sys.stderr)
    results: List[SymbolStats] = []
    for n, (sym, (sector, kind)) in enumerate(sorted(uni.items()), 1):
        bars = fetch_daily(sym)
        if bars is None:
            results.append(SymbolStats(symbol=sym, sector=sector, kind=kind,
                                       error="fetch-failed"))
        else:
            try:
                results.append(analyze_symbol(bars, sector, kind,
                                              args.z_entry, args.timeout))
            except Exception as e:
                results.append(SymbolStats(symbol=sym, sector=sector, kind=kind,
                                           error=f"{type(e).__name__}: {e}"))
        if n % 20 == 0:
            print(f"[SCREENER]   ...{n}/{len(uni)}", file=sys.stderr)
        time.sleep(FETCH_PACE_SEC)
    ok = [s for s in results if not s.error]
    failed = [s.symbol for s in results if s.error]
    if failed:
        print(f"[SCREENER] skipped {len(failed)} symbols: {', '.join(failed)}",
              file=sys.stderr)
    ok.sort(key=composite_score, reverse=True)
    return ok


# ---------------------------------------------------------------------------
# Watch mode -- catch the reversion AS it happens (read-only alerts)
# ---------------------------------------------------------------------------
def run_watch(args) -> None:
    print("[SCREENER] watch mode: read-only trigger detection. Ctrl+C to stop.")
    daily_cache: Dict[str, Bars] = {}
    daily_ts = 0.0
    last_status: Dict[str, str] = {}

    while True:
        now = time.time()
        # refresh daily history every 6h (bands and stats move slowly)
        if now - daily_ts > 6 * 3600 or not daily_cache:
            print("[SCREENER] refreshing daily history...", file=sys.stderr)
            ranked = run_scan(args)
            regime = read_regime()
            write_outputs(ranked, regime, args)
            daily_cache = {}
            watchlist = ([s for s in ranked if s.tradeable or s.status != "NEUTRAL"]
                         or ranked[:15])
            for s in watchlist:
                b = fetch_daily(s.symbol)
                if b is not None:
                    daily_cache[s.symbol] = b
                time.sleep(FETCH_PACE_SEC)
            daily_ts = now
            print(f"[SCREENER] watching {len(daily_cache)} symbols "
                  f"(tradeable or currently stretched).")

        regime = read_regime()
        for sym, bars in daily_cache.items():
            live = fetch_live_price(sym)
            time.sleep(FETCH_PACE_SEC)
            if live is None:
                continue
            bars.live_price = live
            sector = SECTOR_ETFS.get(sym, "watch")
            try:
                s = analyze_symbol(bars, sector, "watch",
                                   args.z_entry, args.timeout)
            except Exception:
                continue
            prev = last_status.get(sym, "NEUTRAL")
            if s.status != prev:
                stamp = datetime.now(ET).strftime("%H:%M:%S")
                go = "NO-GO cost>=edge" if s.no_go else f"net {s.net_expected_move_pct:+.2f}%"
                print(f"[{stamp}] {sym:>6} {prev} -> {s.status} {s.side} "
                      f"z={s.z_now:+.2f} px={s.last_price:.2f} "
                      f"target={s.target_price:.2f} ~{s.expected_revert_bars:.0f} bars | {go}")
                _append_jsonl(TRIGGER_FILE, {
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "symbol": sym, "from": prev, "to": s.status,
                    "side": s.side, "z": s.z_now, "price": s.last_price,
                    "target": s.target_price,
                    "expected_move_pct": s.expected_move_pct,
                    "net_expected_move_pct": s.net_expected_move_pct,
                    "cost_round_trip_pct": s.cost_round_trip_pct,
                    "expected_revert_bars": s.expected_revert_bars,
                    "half_life_bars": s.half_life_bars,
                    "hit_rate": s.hit_rate,
                    "no_go": s.no_go,
                    "regime": regime,
                })
                last_status[sym] = s.status
        time.sleep(max(args.interval, 60))


# ---------------------------------------------------------------------------
# Self-test (offline, no network) -- synthetic OU series with known behavior
# ---------------------------------------------------------------------------
def self_test() -> int:
    rng = np.random.default_rng(7)
    n = 500
    # OU process: half-life ~5 bars around a level of 100
    phi = 0.5 ** (1.0 / 5.0)
    x = np.zeros(n)
    for i in range(1, n):
        x[i] = phi * x[i - 1] + rng.normal(0, 0.6)
    close = 100.0 + x
    high = close + np.abs(rng.normal(0.15, 0.05, n))
    low = close - np.abs(rng.normal(0.15, 0.05, n))
    opn = close + rng.normal(0, 0.05, n)
    vol = np.full(n, 2e6)
    ts = np.arange(n) * 86400 + 1_700_000_000
    bars = Bars("SELFTEST", ts.astype(np.int64), opn, high, low, close, vol)

    failures = []
    hl = half_life(close)
    if not (1.0 <= hl <= 15.0):
        failures.append(f"half-life {hl:.2f} outside [1,15] for a 5-bar OU")
    h = hurst_exponent(close)
    if h >= 0.5:
        failures.append(f"hurst {h:.3f} >= 0.5 on a mean-reverting series")
    z, _, _ = zscore_series(close)
    events, _ = extract_events(z, close)
    if len(events) < 5:
        failures.append(f"only {len(events)} events on 500 OU bars")
    elif sum(e.reverted for e in events) / len(events) < 0.6:
        failures.append("hit rate < 60% on a pure OU series")
    sp = corwin_schultz_spread(high, low, close)
    if not (0.0 <= sp < 0.05):
        failures.append(f"CS spread {sp:.4f} out of range")
    cost = round_trip_cost_pct(100.0, sp)
    if cost <= 0:
        failures.append("round-trip cost model returned <= 0")
    s = analyze_symbol(bars, "self-test", "custom")
    if s.events != len(events):
        failures.append("analyze_symbol event count mismatch")

    # trending series must NOT look mean-reverting
    trend = 100.0 + np.cumsum(rng.normal(0.3, 0.5, n))
    trend_bars = Bars("TREND", ts.astype(np.int64), trend, trend + 0.3,
                      np.maximum(trend - 0.3, 1.0), trend, vol)
    st = analyze_symbol(trend_bars, "self-test", "custom")
    if st.hurst < 0.5:
        failures.append(f"trending series scored hurst {st.hurst} < 0.5")

    if failures:
        for f in failures:
            print(f"[SELF-TEST] FAIL: {f}")
        return 1
    print(f"[SELF-TEST] PASS: half-life={hl:.2f} bars (target ~5), "
          f"hurst={h:.3f}, events={len(events)}, "
          f"hit={sum(e.reverted for e in events) / len(events):.0%}, "
          f"CS spread={sp * 100:.3f}%, cost_rt={cost:.3f}%")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def parse_args():
    p = argparse.ArgumentParser(
        description="Read-only sector + mid-cap mean-reversion screener "
                    "(net-of-cost ranked; no IB, no orders).")
    p.add_argument("--z-entry", type=float, default=Z_ENTRY)
    p.add_argument("--timeout", type=int, default=EVENT_TIMEOUT,
                   help="bars before an unresolved excursion counts as a fail")
    p.add_argument("--min-dollar-vol", type=float, default=MIN_DOLLAR_VOL)
    p.add_argument("--top", type=int, default=30)
    p.add_argument("--symbols", help="comma list: scan only these")
    p.add_argument("--universe", help="JSON file: [\"SYM\",...] or {\"SYM\": \"sector\"}")
    p.add_argument("--from-scanner",
                   help="merge symbols from existing scanner JSON output "
                        "(premarket_candidates.json or sector screener --json)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--watch", action="store_true",
                   help="loop: journal STRETCHED/TRIGGER transitions live")
    p.add_argument("--interval", type=int, default=300,
                   help="watch poll seconds (min 60)")
    p.add_argument("--no-journal", action="store_true")
    p.add_argument("--self-test", action="store_true")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    if args.self_test:
        return self_test()

    global MIN_DOLLAR_VOL
    MIN_DOLLAR_VOL = args.min_dollar_vol

    if args.watch:
        try:
            run_watch(args)
        except KeyboardInterrupt:
            print("\n[SCREENER] watch stopped.")
        return 0

    ranked = run_scan(args)
    if not ranked:
        print("[SCREENER] no symbols analyzed (network down?)", file=sys.stderr)
        return 1
    regime = read_regime()
    if args.json:
        print(json.dumps({"regime": regime,
                          "rankings": [asdict(s) for s in ranked]},
                         indent=2, default=str))
    else:
        print_table(ranked, args.top, regime)
    if not args.no_journal:
        write_outputs(ranked, regime, args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
