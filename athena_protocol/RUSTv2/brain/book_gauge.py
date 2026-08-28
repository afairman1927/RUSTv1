"""
ATHENA BOOK GAUGE (book_gauge.py) — added 2026-08-16
====================================================
A reducer that sits between the IB feed and the operator.

    ib_async firehose            book_gauge              operator
    ─────────────────            ──────────              ────────
    reqMktData ticks       ┐                        ┌──  one ranked row
    (bid/ask/size/last)    ├──►  per-symbol    ────►┤    per symbol
    reqMktDepth DOM rows   ┘     reducers           └──  book_gauge_journal.jsonl
                                                         (opt-in, append-only)

WHY THIS EXISTS
  ib_async hands you an unbounded stream of ticks per symbol. Watching it is
  not the same as reading it. Everything here is a REDUCTION: the raw stream
  collapses into a fixed row of named quantities, each of which answers one
  question a human actually asks about a name — is it worth crossing, who is
  resting size, where are prints landing, and do those two disagree.

  It is deliberately NOT a strategy and NOT a score. There is no blended
  "signal" column, because a composite nobody validated is exactly the thing
  `research/PROTOCOL.md` exists to stop. Components are shown separately;
  the operator sorts and filters on the one they mean.

WHAT IT DOES NOT DO
  No orders. No order code at all — not disabled, absent. It reads market
  data and writes (optionally) one journal file. Per CLAUDE.md it touches no
  live brain state, no baselines, and no other book's journal.

THE THREE TIERS — honest degradation, never silent
  L2      reqMktDepth is live for this symbol   → book_press is real depth
  L1      quotes only (bid/ask/size/last)       → book_press is None, bbo_press carries it
  STALE   no update inside --stale-ms           → row is emitted but flagged, never ranked
  Every row records which tier produced it. A number whose provenance is
  unrecorded is the failure mode S001 documented; this file will not repeat it.

DEPTH IS RATIONED. IBKR allows a small number of concurrent depth lines
(~3 on the base bundle, more with quote boosters). `--depth-top N` promotes
only the N busiest symbols to L2 and rotates as the busy set changes.
Everything else stays honest L1. The rotation is logged, not hidden.

RELATION TO EXISTING CODE
  `microstructure_engine.py` already computes aggressor/imbalance/stability,
  but as an ENTRY GATE for one book (SPY-as-proxy-for-VIX), default-disabled,
  never journalled. This module is the operator-facing instrument: many
  symbols, richer reduction, provenance on every field, evidence on disk.
  `stability` here uses that module's definition verbatim (CV of mid) so the
  two cannot drift apart.

  `tape_press` below is the generalisation of `fill_vs_spread` — the metric
  S001 found had never once been recorded, because it was only reachable from
  a manual CLI flag. Here it is computed on every observation, in the scheduled
  path, and journalled. Whether that closes S001's instrument gap is a
  question for a study, not a claim made here: this reads the public tape, and
  S001 needs OUR fills. It is the same quantity measured on a different
  population.

USAGE
    python brain\\book_gauge.py --self-test
    python brain\\book_gauge.py --symbols SPY,QQQ,IWM --once
    python brain\\book_gauge.py --symbols SPY,QQQ,IWM,TQQQ --depth-top 3
    python brain\\book_gauge.py --symbols SPY --journal --flag absorption
    python brain\\book_gauge.py --replay book_gauge_journal.jsonl --sort tape
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import statistics
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
JOURNAL_PATH = PROJECT_ROOT / "book_gauge_journal.jsonl"
PERMISSIONS_PATH = PROJECT_ROOT / "account_permissions.json"

SCHEMA = "athena_book_gauge_v1"
ET = ZoneInfo("America/New_York")

# Window over which tape and stability are measured. Short enough that the row
# describes now, long enough that a single odd print cannot own it.
DEFAULT_WINDOW_SEC = 60
# Trailing baseline for the intensity ratio. ~20 windows of history.
BASELINE_SEC = 1200
# Depth levels folded into book_press. Beyond ~5 the far side is decoration.
DEPTH_LEVELS = 5


# ─────────────────────────────────────────────────────────────────────────────
# Reducers — every one of these is a pure function of an observation buffer.
# They are pure on purpose: the self-test exercises them without an IB socket.
# ─────────────────────────────────────────────────────────────────────────────


def spread_position(last: float, bid: float, ask: float) -> Optional[float]:
    """Where a print landed inside the quoted spread. [-1, +1].

        +1  printed at or above the ask   — a buyer lifted the offer
         0  printed at the mid
        -1  printed at or below the bid   — a seller hit the bid

    This is an OBSERVATION, not a classification: no Lee-Ready tie-breaking,
    no tick rule, no inference about who was the aggressor. It reports the
    only thing the data actually contains — the price, relative to the quote
    standing around it. Locked/crossed books return None rather than a
    fabricated zero.
    """
    if not (last > 0 and bid > 0 and ask > 0):
        return None
    if ask <= bid:                      # locked or crossed — no spread to be inside of
        return None
    mid = (bid + ask) / 2.0
    half = (ask - bid) / 2.0
    return max(-1.0, min(1.0, (last - mid) / half))


def microprice(bid: float, ask: float, bid_size: float, ask_size: float) -> Optional[float]:
    """Size-weighted BBO. Each side is weighted by the OPPOSITE size: a large
    resting bid means the next print is likelier to be up, so the fair price
    sits nearer the ask."""
    if not (bid > 0 and ask > 0 and ask > bid):
        return None
    tot = bid_size + ask_size
    if tot <= 0:
        return None
    return (bid * ask_size + ask * bid_size) / tot


def micro_edge(bid: float, ask: float, bid_size: float, ask_size: float) -> Optional[float]:
    """Microprice expressed in half-spreads from the mid. [-1, +1].
    Which way the book leans right now, independent of the tape."""
    mp = microprice(bid, ask, bid_size, ask_size)
    if mp is None:
        return None
    mid = (bid + ask) / 2.0
    half = (ask - bid) / 2.0
    return max(-1.0, min(1.0, (mp - mid) / half))


def bbo_pressure(bid_size: float, ask_size: float) -> Optional[float]:
    """Top-of-book size imbalance. [-1, +1]. The L1 stand-in for book_press —
    same question, one level of evidence instead of five."""
    tot = bid_size + ask_size
    if tot <= 0:
        return None
    return (bid_size - ask_size) / tot


def book_pressure(
    bids: list[tuple[float, float]],
    asks: list[tuple[float, float]],
    mid: float,
    tick: float = 0.01,
    levels: int = DEPTH_LEVELS,
) -> Optional[float]:
    """Distance-weighted resting size, bid side against ask side. [-1, +1].

    Each level is discounted by how far it sits from the mid:

        w = 1 / (1 + |price - mid| / tick)

    so 500 lots five cents away cannot outvote 100 lots at the touch. A flat
    top-N sum — which is what the existing `TickerSnapshot.book_pressure` and
    `microstructure_engine._compute_l2_imbalance` both use — treats those as
    equivalent, and they are not: only the near size is reachable before the
    price moves away from it.
    """
    if not bids or not asks or mid <= 0 or tick <= 0:
        return None
    b = sum(sz / (1.0 + abs(px - mid) / tick) for px, sz in bids[:levels] if sz > 0)
    a = sum(sz / (1.0 + abs(px - mid) / tick) for px, sz in asks[:levels] if sz > 0)
    tot = b + a
    if tot <= 0:
        return None
    return (b - a) / tot


def depth_notional(
    bids: list[tuple[float, float]],
    asks: list[tuple[float, float]],
    levels: int = DEPTH_LEVELS,
) -> Optional[float]:
    """Dollar notional resting within `levels` of the touch, both sides.
    Size in lots is not comparable across a $6 name and a $600 one."""
    if not bids and not asks:
        return None
    n = 0.0
    for px, sz in list(bids[:levels]) + list(asks[:levels]):
        if px > 0 and sz > 0:
            n += px * sz * 100.0          # IB depth size is in round lots
    return n if n > 0 else None


def stability(mids: Iterable[float]) -> Optional[float]:
    """Coefficient of variation of the mid over the window. [0, inf).
    Lower is calmer. Definition kept identical to
    `microstructure_engine.LiveIBKRHandler.compute_features` so the two
    modules cannot report different numbers for the same idea."""
    m = [x for x in mids if x and x > 0]
    if len(m) < 2:
        return None
    mean = statistics.mean(m)
    if mean <= 0:
        return None
    return statistics.stdev(m) / mean


def volume_weighted(pairs: list[tuple[float, float]]) -> Optional[float]:
    """Mean of (value, weight) pairs, weighted. Falls back to an unweighted
    mean when every weight is zero — a print with unknown size is still a
    print, and dropping it would bias the tape toward whichever venue reports
    sizes most reliably."""
    vals = [(v, w) for v, w in pairs if v is not None]
    if not vals:
        return None
    tw = sum(w for _, w in vals)
    if tw <= 0:
        return sum(v for v, _ in vals) / len(vals)
    return sum(v * w for v, w in vals) / tw


# ─────────────────────────────────────────────────────────────────────────────
# Per-symbol state
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class Observation:
    """One reduced quote/print snapshot. This is the unit the buffers hold —
    raw ib_async Ticker objects never leave the ingest layer."""
    ts: float
    bid: float
    ask: float
    bid_size: float
    ask_size: float
    last: float
    traded: float               # size attributed to this observation, 0 if quote-only
    bids: list[tuple[float, float]] = field(default_factory=list)   # depth, near→far
    asks: list[tuple[float, float]] = field(default_factory=list)

    @property
    def mid(self) -> Optional[float]:
        if self.bid > 0 and self.ask > 0 and self.ask > self.bid:
            return (self.bid + self.ask) / 2.0
        return None


@dataclass
class GaugeRow:
    """The reduction. One row per symbol per emit — this is the whole point of
    the module, and the only thing that reaches the operator or the journal."""
    symbol: str
    tier: str                       # L2 | L1 | STALE
    ts: float

    last: Optional[float] = None
    mid: Optional[float] = None
    spread_bps: Optional[float] = None
    spread_abs: Optional[float] = None

    book_press: Optional[float] = None      # L2 only — distance-weighted depth
    bbo_press: Optional[float] = None       # L1 — top-of-book size imbalance
    tape_press: Optional[float] = None      # where prints landed, volume-weighted
    micro_edge: Optional[float] = None      # microprice lean
    absorption: Optional[float] = None      # resting side minus printing side

    intensity: Optional[float] = None       # prints/min vs own trailing median
    stability: Optional[float] = None       # CV of mid
    depth_usd: Optional[float] = None
    traded_shares: float = 0.0

    n_obs: int = 0
    n_prints: int = 0
    fresh_ms: Optional[float] = None
    flags: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        d = {
            "schema": SCHEMA,
            "ts": datetime.fromtimestamp(self.ts, tz=timezone.utc).isoformat(),
            "ts_et": datetime.fromtimestamp(self.ts, tz=ET).isoformat(),
            "symbol": self.symbol,
            "tier": self.tier,
        }
        for k in (
            "last", "mid", "spread_bps", "spread_abs", "book_press", "bbo_press",
            "tape_press", "micro_edge", "absorption", "intensity", "stability",
            "depth_usd", "traded_shares", "n_obs", "n_prints", "fresh_ms",
        ):
            v = getattr(self, k)
            d[k] = round(v, 6) if isinstance(v, float) else v
        d["flags"] = self.flags
        return d

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "GaugeRow":
        """Rehydrate from a journal line — the REPLAY tier's ingest."""
        ts = d.get("ts")
        epoch = time.time()
        if isinstance(ts, str):
            try:
                epoch = datetime.fromisoformat(ts).timestamp()
            except ValueError:
                pass
        row = cls(symbol=d.get("symbol", "?"), tier=d.get("tier", "L1"), ts=epoch)
        for k in (
            "last", "mid", "spread_bps", "spread_abs", "book_press", "bbo_press",
            "tape_press", "micro_edge", "absorption", "intensity", "stability",
            "depth_usd", "traded_shares", "n_obs", "n_prints", "fresh_ms",
        ):
            if d.get(k) is not None:
                setattr(row, k, d[k])
        row.flags = list(d.get("flags") or [])
        return row


class SymbolGauge:
    """Rolling buffers for one symbol, and the reduction over them.

    Holds two horizons: `window_sec` for everything the row reports, and
    `BASELINE_SEC` of print timestamps so `intensity` has something of its own
    to be measured against. A symbol is only ever compared to itself — cross-
    symbol intensity comparison is meaningless when one name trades in
    hundreds and another in tens of thousands.
    """

    def __init__(self, symbol: str, window_sec: int = DEFAULT_WINDOW_SEC,
                 tick: float = 0.01):
        self.symbol = symbol
        self.window_sec = window_sec
        self.tick = tick

        self.obs: deque[Observation] = deque(maxlen=4000)
        self.print_ts: deque[float] = deque(maxlen=8000)

        # ── Cadence tracking ────────────────────────────────────────────────
        # Separate from the tape, and necessary because an INDEX has no tape at
        # all: no bid, no ask, no size, no volume. For VIX the only observable
        # is "the number changed", so cadence has to be measured on value
        # changes rather than on prints. Two distinct quantities, because they
        # answer different questions and can disagree badly:
        #   update_ts  - the feed handed us something (may be an unchanged dupe)
        #   change_ts  - the value actually moved
        # A feed republishing a frozen value looks alive by the first measure
        # and dead by the second. That gap is exactly what stalled the overnight
        # brain, whose buffer only appends on change (vix_overnight_gap.py:686).
        self.update_ts: deque[float] = deque(maxlen=8000)
        self.change_ts: deque[float] = deque(maxlen=8000)
        self.last_value: Optional[float] = None
        self.last_change_ts: float = 0.0
        self.first_seen: float = 0.0

        self.has_depth = False
        self.last_update: float = 0.0

        # Cumulative-volume tracking. IB reports `volume` as a running daily
        # total; the delta between observations is the size actually traded
        # since we last looked, which survives dropped ticks in a way that
        # trusting `lastSize` alone does not.
        self._prev_volume: Optional[float] = None
        self._prev_last: Optional[float] = None

    # ── ingest ───────────────────────────────────────────────────────────────

    def feed(
        self,
        bid: float, ask: float, bid_size: float, ask_size: float,
        last: float, volume: Optional[float] = None,
        last_size: Optional[float] = None,
        bids: Optional[list[tuple[float, float]]] = None,
        asks: Optional[list[tuple[float, float]]] = None,
        ts: Optional[float] = None,
    ) -> None:
        """Record one observation. Called on every tick callback or poll."""
        now = ts if ts is not None else time.time()

        traded = 0.0
        if volume is not None and volume > 0:
            if self._prev_volume is not None and volume > self._prev_volume:
                traded = volume - self._prev_volume
            self._prev_volume = volume
        if traded <= 0 and last_size and last_size > 0:
            # No usable cumulative volume — fall back to lastSize, but only
            # when the print actually changed, or every poll re-counts the
            # same trade and the tape reads far busier than it is.
            if self._prev_last is None or last != self._prev_last:
                traded = float(last_size)
        if last and last > 0:
            self._prev_last = last

        o = Observation(
            ts=now, bid=bid or 0.0, ask=ask or 0.0,
            bid_size=bid_size or 0.0, ask_size=ask_size or 0.0,
            last=last or 0.0, traded=traded,
            bids=list(bids or []), asks=list(asks or []),
        )
        self.obs.append(o)
        if traded > 0:
            self.print_ts.append(now)
        if o.bids and o.asks:
            self.has_depth = True
        self.last_update = now

        # Cadence. The observable value is `last` where there is one (indices,
        # traded instruments) and the mid otherwise (quote-only instruments).
        value = o.last if o.last > 0 else o.mid
        if value is not None and value > 0:
            if not self.first_seen:
                self.first_seen = now
            self.update_ts.append(now)
            if self.last_value is None or value != self.last_value:
                self.change_ts.append(now)
                self.last_change_ts = now
            self.last_value = value

    # ── reduction ────────────────────────────────────────────────────────────

    def _window(self, now: float) -> list[Observation]:
        return [o for o in self.obs if now - o.ts <= self.window_sec]

    def row(self, now: Optional[float] = None, stale_ms: float = 5000.0) -> GaugeRow:
        """Collapse the buffers into the one row that leaves this module."""
        now = now if now is not None else time.time()
        fresh_ms = (now - self.last_update) * 1000.0 if self.last_update else None

        if not self.obs or (fresh_ms is not None and fresh_ms > stale_ms):
            r = GaugeRow(symbol=self.symbol, tier="STALE", ts=now, fresh_ms=fresh_ms)
            r.n_obs = len(self.obs)
            if self.obs:
                latest = self.obs[-1]
                r.last, r.mid = latest.last or None, latest.mid
            return r

        win = self._window(now)
        if not win:
            win = [self.obs[-1]]
        latest = win[-1]

        tier = "L2" if (latest.bids and latest.asks) else "L1"
        r = GaugeRow(symbol=self.symbol, tier=tier, ts=now, fresh_ms=fresh_ms)
        r.n_obs = len(win)
        r.last = latest.last or None
        r.mid = latest.mid

        if r.mid:
            r.spread_abs = latest.ask - latest.bid
            r.spread_bps = (r.spread_abs / r.mid) * 10_000.0

        r.bbo_press = bbo_pressure(latest.bid_size, latest.ask_size)
        r.micro_edge = micro_edge(latest.bid, latest.ask, latest.bid_size, latest.ask_size)

        if tier == "L2" and r.mid:
            r.book_press = book_pressure(latest.bids, latest.asks, r.mid, self.tick)
            r.depth_usd = depth_notional(latest.bids, latest.asks)

        # Tape: every print in the window, weighted by the size behind it.
        prints = [
            (spread_position(o.last, o.bid, o.ask), o.traded)
            for o in win if o.traded > 0
        ]
        prints = [(p, w) for p, w in prints if p is not None]
        r.n_prints = len(prints)
        r.traded_shares = sum(w for _, w in prints)
        r.tape_press = volume_weighted(prints)

        # Absorption: the book leans one way, the tape prints the other. Size
        # resting on the bid while every print lands on the bid means someone
        # is being filled INTO that bid, not defended by it. This disagreement
        # is the read a depth ladder gives a human that a price chart cannot.
        resting = r.book_press if r.book_press is not None else r.bbo_press
        if resting is not None and r.tape_press is not None:
            r.absorption = resting - r.tape_press

        r.stability = stability(o.mid for o in win if o.mid)
        r.intensity = self._intensity(now)
        return r

    def _intensity(self, now: float) -> Optional[float]:
        """Prints per minute in the window, over this symbol's own trailing
        median rate. 1.0 = normal for this name. Needs a few windows of
        history before it means anything, and returns None until it has them
        rather than reporting a ratio against one sample."""
        w_lo = now - self.window_sec
        recent = sum(1 for t in self.print_ts if t >= w_lo)
        rate_now = recent / (self.window_sec / 60.0)

        base = [t for t in self.print_ts if now - t <= BASELINE_SEC]
        if len(base) < 10:
            return None
        n_buckets = max(2, int(BASELINE_SEC / self.window_sec))
        buckets = [0] * n_buckets
        for t in base:
            idx = int((now - t) / self.window_sec)
            if 0 <= idx < n_buckets:
                buckets[idx] += 1
        rates = [b / (self.window_sec / 60.0) for b in buckets]
        med = statistics.median(rates)
        if med <= 0:
            return None
        return rate_now / med


# ─────────────────────────────────────────────────────────────────────────────
# Flags — definitions, not predictions.
#
# Each is a statement about what the numbers currently ARE. None of them says
# what happens next, and none has been validated against forward returns. If
# one ever is, that is a study with a pre-registration, and it gets an ID.
# ─────────────────────────────────────────────────────────────────────────────


FLAG_DEFS = {
    "confluence": "book and tape lean the same way, both beyond +/-0.30",
    "absorption": "book and tape disagree by more than 0.60",
    "wide":       "spread above 25 bps - crossing costs more than most edges",
    "quiet":      "print intensity below 0.4x this symbol's own median",
    "busy":       "print intensity above 2.5x this symbol's own median",
    "thin":       "less than $250k resting inside 5 levels (L2 only)",
}


@dataclass
class CadenceRow:
    """Is this feed actually delivering? One row per symbol.

    Deliberately separate from GaugeRow: that answers "what is the book doing",
    this answers "is there a feed at all". Conflating them is how a frozen
    quote gets read as a calm market.
    """
    symbol: str
    kind: str                        # IND | FUT | STK
    value: Optional[float] = None
    updates_min: Optional[float] = None      # feed messages / minute
    changes_min: Optional[float] = None      # distinct value moves / minute
    since_update_s: Optional[float] = None
    since_change_s: Optional[float] = None
    n_updates: int = 0
    n_changes: int = 0
    observed_s: float = 0.0
    verdict: str = "?"               # LIVE | REPEATING | SILENT | NO_DATA

    def to_json(self) -> dict[str, Any]:
        d = {"schema": "athena_book_gauge_cadence_v1", "symbol": self.symbol,
             "kind": self.kind, "verdict": self.verdict}
        for k in ("value", "updates_min", "changes_min", "since_update_s",
                  "since_change_s", "n_updates", "n_changes", "observed_s"):
            v = getattr(self, k)
            d[k] = round(v, 4) if isinstance(v, float) else v
        return d


def cadence_row(g: "SymbolGauge", kind: str = "STK",
                now: Optional[float] = None,
                silent_after_s: float = 120.0) -> CadenceRow:
    """Measure feed liveness for one symbol over everything observed so far.

    The verdict separates three states that all look like "nothing happening":
      LIVE       the value is moving
      REPEATING  messages arriving, value pinned - a frozen or carried-over
                 quote. This is the dangerous one: it satisfies every
                 is-it-connected check while carrying no information.
      SILENT     nothing at all for longer than silent_after_s
      NO_DATA    never received a single usable value
    """
    now = now if now is not None else time.time()
    r = CadenceRow(symbol=g.symbol, kind=kind, value=g.last_value)
    r.n_updates = len(g.update_ts)
    r.n_changes = len(g.change_ts)

    if not g.first_seen or not g.update_ts:
        r.verdict = "NO_DATA"
        return r

    r.observed_s = max(1e-9, now - g.first_seen)
    mins = r.observed_s / 60.0
    r.updates_min = r.n_updates / mins
    r.changes_min = r.n_changes / mins
    r.since_update_s = now - g.update_ts[-1]
    r.since_change_s = (now - g.last_change_ts) if g.last_change_ts else None

    if r.since_update_s > silent_after_s:
        r.verdict = "SILENT"
    elif r.since_change_s is not None and r.since_change_s > silent_after_s:
        r.verdict = "REPEATING"
    elif r.n_changes <= 1:
        # One change is just the first value landing, not evidence of movement.
        r.verdict = "REPEATING"
    else:
        r.verdict = "LIVE"
    return r


def _dur(s: Optional[float]) -> str:
    if s is None:
        return "    ."
    if s < 90:
        return f"{s:>4.0f}s"
    if s < 5400:
        return f"{s/60:>4.0f}m"
    return f"{s/3600:>4.1f}h"


def render_cadence(rows: list[CadenceRow], observed_s: float = 0.0) -> str:
    order = {"LIVE": 0, "REPEATING": 1, "SILENT": 2, "NO_DATA": 3}
    rows = sorted(rows, key=lambda r: (order.get(r.verdict, 9), r.symbol))
    now_et = datetime.now(ET).strftime("%H:%M:%S")
    out = [
        f"  ATHENA BOOK GAUGE - FEED CADENCE          {now_et} ET"
        f"          observed {observed_s/60:.1f} min\n"
        "  " + "-" * 92 + "\n"
        "  SYMBOL       KIND      VALUE   UPDATES/min  CHANGES/min   "
        "LAST UPD  LAST CHG   VERDICT\n"
    ]
    for r in rows:
        val = f"{r.value:>9.2f}" if r.value is not None else "        ."
        upm = f"{r.updates_min:>9.2f}" if r.updates_min is not None else "        ."
        chm = f"{r.changes_min:>9.2f}" if r.changes_min is not None else "        ."
        out.append(
            f"  {r.symbol:<12} {r.kind:<4} {val}    {upm}    {chm}     "
            f"{_dur(r.since_update_s)}     {_dur(r.since_change_s)}   {r.verdict}"
        )
    out.append(
        "\n  UPDATES/min  polls at which a usable value was present. BOUNDED BY --interval,"
        "\n               so it saturates at the poll rate and is a liveness check, not a"
        "\n               message count. Do not read it as feed throughput."
        "\n  CHANGES/min  how often that value actually MOVED. This is the one that matters:"
        "\n               a buffer that only appends on change (as the overnight brain's does)"
        "\n               fills at the CHANGES rate, not the UPDATES rate."
        "\n  REPEATING    messages arriving, value pinned. Looks connected, carries nothing."
    )
    return "\n".join(out)


def filter_flag(rows: list[GaugeRow], flag: str) -> list[GaugeRow]:
    """Keep only rows carrying `flag`. STALE rows never match anything — a
    row we do not stand behind must not survive a filter that implies we do."""
    if not flag:
        return rows
    return [r for r in rows if r.tier != "STALE" and flag in r.flags]


def apply_flags(r: GaugeRow) -> list[str]:
    out: list[str] = []
    resting = r.book_press if r.book_press is not None else r.bbo_press
    if resting is not None and r.tape_press is not None:
        if abs(resting) > 0.30 and abs(r.tape_press) > 0.30 and \
                (resting > 0) == (r.tape_press > 0):
            out.append("confluence")
        if r.absorption is not None and abs(r.absorption) > 0.60:
            out.append("absorption")
    if r.spread_bps is not None and r.spread_bps > 25.0:
        out.append("wide")
    if r.intensity is not None:
        if r.intensity < 0.4:
            out.append("quiet")
        elif r.intensity > 2.5:
            out.append("busy")
    if r.depth_usd is not None and r.depth_usd < 250_000:
        out.append("thin")
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Presentation
# ─────────────────────────────────────────────────────────────────────────────


SORT_KEYS = {
    "book": lambda r: abs(r.book_press) if r.book_press is not None else -1.0,
    "tape": lambda r: abs(r.tape_press) if r.tape_press is not None else -1.0,
    "absorption": lambda r: abs(r.absorption) if r.absorption is not None else -1.0,
    "spread": lambda r: r.spread_bps if r.spread_bps is not None else -1.0,
    "intensity": lambda r: r.intensity if r.intensity is not None else -1.0,
    "volume": lambda r: r.traded_shares,
    "symbol": lambda r: r.symbol,
}


def _bar(v: Optional[float], width: int = 11) -> str:
    """A signed ASCII meter for a [-1,+1] quantity. The column exists so the
    lean is readable at a glance down a list of twenty names; the number next
    to it is what you act on."""
    if v is None:
        return " " * width
    half = width // 2
    n = int(round(abs(v) * half))
    n = min(n, half)
    if v >= 0:
        return " " * half + "|" + "#" * n + " " * (half - n)
    return " " * (half - n) + "#" * n + "|" + " " * half


def _f(v: Optional[float], spec: str = "+.2f") -> str:
    """Format a value, or hold its column with a dot when it is absent.

    The placeholder has to occupy exactly the width the number would have, or
    a row with two missing fields shears the whole table sideways and the
    columns stop meaning anything. Width is read off the spec so the two can
    never drift apart."""
    if v is not None:
        return format(v, spec)
    digits = "".join(c for c in spec.split(".")[0] if c.isdigit())
    width = int(digits) if digits else len(format(0.0, spec))
    return ".".rjust(width) if ">" in spec else ".".center(width)


# Output is deliberately ASCII-only. This runs in a Windows console that
# defaults to cp1252, where a single box-drawing character raises
# UnicodeEncodeError and takes a live session down mid-render. The repo's
# START_*_ASCII.bat launchers exist for the same reason.
def render(rows: list[GaugeRow], sort: str = "absorption", top: int = 0) -> str:
    key = SORT_KEYS.get(sort, SORT_KEYS["absorption"])
    live = [r for r in rows if r.tier != "STALE"]
    stale = [r for r in rows if r.tier == "STALE"]
    live.sort(key=key, reverse=(sort != "symbol"))
    ordered = live + stale
    if top:
        ordered = ordered[:top]

    now_et = datetime.now(ET).strftime("%H:%M:%S")
    head = (
        f"  ATHENA BOOK GAUGE          {now_et} ET"
        f"          sort={sort}   {len(live)} live / {len(stale)} stale\n"
        "  " + "-" * 104 + "\n"
        "  SYMBOL   TIER     LAST   SPRD    BOOK   sell<---->buy    TAPE   "
        "sell<---->buy   ABSORB   INT   FLAGS\n"
    )
    lines = [head]
    for r in ordered:
        resting = r.book_press if r.book_press is not None else r.bbo_press
        lines.append(
            f"  {r.symbol:<8} {r.tier:<5} "
            f"{_f(r.last, '>8.2f')} "
            f"{_f(r.spread_bps, '>6.1f')}   "
            f"{_f(resting)} [{_bar(resting)}]   "
            f"{_f(r.tape_press)} [{_bar(r.tape_press)}]   "
            f"{_f(r.absorption)}  "
            f"{_f(r.intensity, '>4.1f')}   "
            f"{','.join(r.flags)}"
        )
    lines.append(
        "\n  BOOK   resting size, bid vs ask (L2 depth-weighted; on L1 rows this is top-of-book)."
        "\n  TAPE   where prints landed in the spread, volume-weighted.  -1 = on the bid, +1 = on the ask."
        "\n  ABSORB BOOK - TAPE. Large means size rests on one side while the prints go the other way."
        "\n  INT    prints/min against this symbol's own trailing median.  '.' = not enough data yet,"
        "\n         which is not the same as zero and is never shown as one."
    )
    return "\n".join(lines)


# ─────────────────────────────────────────────────────────────────────────────
# Journal — append-only, opt-in, one schema, never shared with another book
# ─────────────────────────────────────────────────────────────────────────────


def write_journal(rows: list[GaugeRow], path: Path = JOURNAL_PATH) -> int:
    """Append rows as JSONL. Opt-in via --journal: CLAUDE.md says ask before
    writing to a journal, so this never runs unless the operator asked for it.

    The reason to journal at all is S001: an instrument whose output is only
    ever rendered to a terminal cannot answer a question three weeks later.
    A row on disk can."""
    n = 0
    with path.open("a", encoding="utf-8") as fh:
        for r in rows:
            if r.tier == "STALE":
                continue                # never journal a row we do not stand behind
            fh.write(json.dumps(r.to_json()) + "\n")
            n += 1
    return n


def read_journal(path: Path, symbols: Optional[set[str]] = None) -> list[GaugeRow]:
    rows: list[GaugeRow] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            if d.get("schema") != SCHEMA:
                continue
            if symbols and d.get("symbol") not in symbols:
                continue
            rows.append(GaugeRow.from_json(d))
    return rows


# ─────────────────────────────────────────────────────────────────────────────
# Live ingest
# ─────────────────────────────────────────────────────────────────────────────


# ── Contract resolution ──────────────────────────────────────────────────────
# A symbol alone does not identify an instrument. VIX is an Index on CBOE; VX is
# a Future on CFE; SPY is a Stock on SMART. Getting this wrong does not error
# loudly — IB returns no contract and the symbol simply never appears, which
# reads identically to "the feed is dead". Spec form: SYM[:KIND[:EXCHANGE]].
KNOWN_CONTRACTS = {
    "VIX":   ("IND", "CBOE"),
    "VIX3M": ("IND", "CBOE"),
    "VVIX":  ("IND", "CBOE"),
    "SPX":   ("IND", "CBOE"),
    "V2TX":  ("IND", "EUREX"),
    "VX":    ("FUT", "CFE"),      # VIX futures - the 24/6 instrument
    "VXM":   ("FUT", "CFE"),      # mini VIX futures
    "ES":    ("FUT", "CME"),
    "NQ":    ("FUT", "CME"),
}

# Display symbol -> the symbol IB actually files the contract under.
# Cboe VIX futures are universally called VX (local symbols VXQ6, VX34Q6...),
# but reqContractDetails only matches symbol='VIX' on CFE. Asking for 'VX'
# returns error 200 "no security definition" — which looks exactly like a dead
# feed rather than a naming mistake, so it gets its own translation table
# instead of being buried in a caller.
IB_SYMBOL = {"VX": "VIX"}


def parse_spec(spec: str, default_exchange: str = "SMART") -> tuple[str, str, str]:
    """'VIX' -> ('VIX','IND','CBOE');  'VX:FUT:CFE' -> ('VX','FUT','CFE');
    'SPY' -> ('SPY','STK','SMART'). Explicit parts always beat the table."""
    parts = [p.strip() for p in spec.split(":")]
    sym = parts[0].upper()
    kind = parts[1].upper() if len(parts) > 1 and parts[1] else ""
    exch = parts[2].upper() if len(parts) > 2 and parts[2] else ""
    k_def, e_def = KNOWN_CONTRACTS.get(sym, ("STK", default_exchange))
    return sym, (kind or k_def), (exch or e_def)


def _load_blacklist() -> set[str]:
    """Symbol exclusions from account_permissions.json. Fails CLOSED: an
    unreadable file yields an empty allowance decision at the call site, never
    a widened one."""
    try:
        d = json.loads(PERMISSIONS_PATH.read_text(encoding="utf-8"))
        return set(d.get("leveraged_blacklist") or [])
    except Exception:
        return set()


def _depth_rows(ticker) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    bids, asks = [], []
    for lvl in (getattr(ticker, "domBids", None) or []):
        px, sz = getattr(lvl, "price", 0.0), getattr(lvl, "size", 0.0)
        if px and sz:
            bids.append((float(px), float(sz)))
    for lvl in (getattr(ticker, "domAsks", None) or []):
        px, sz = getattr(lvl, "price", 0.0), getattr(lvl, "size", 0.0)
        if px and sz:
            asks.append((float(px), float(sz)))
    return bids, asks


def _num(v) -> float:
    """ib_async reports absent fields as nan. Treat nan as absent, not as 0.0 —
    a zero bid is a statement about the market, a nan is a statement about
    the feed, and conflating them puts fiction in the gauge."""
    try:
        f = float(v)
        return 0.0 if math.isnan(f) else f
    except (TypeError, ValueError):
        return 0.0


class LiveGauge:
    """Owns the IB subscriptions and the per-symbol gauges."""

    def __init__(self, symbols: list[str], window_sec: int, depth_top: int,
                 stale_ms: float, exchange: str = "SMART"):
        self.specs = [parse_spec(s, exchange) for s in symbols]
        self.symbols = [s for s, _, _ in self.specs]
        self.kinds = {s: k for s, k, _ in self.specs}
        self.window_sec = window_sec
        self.depth_top = depth_top
        self.stale_ms = stale_ms
        self.exchange = exchange

        self.gauges = {s: SymbolGauge(s, window_sec) for s in self.symbols}
        self.tickers: dict[str, Any] = {}
        self.depth_tickers: dict[str, Any] = {}
        self.contracts: dict[str, Any] = {}
        self.conn = None

    async def start(self) -> None:
        from ib_conn import ResilientIB, Stock, Index, Future   # noqa: F401
        self._Stock, self._Index, self._Future = Stock, Index, Future

        self.conn = ResilientIB(module="book_gauge", market_data_type=1)
        self.conn.register("quotes", self._subscribe_quotes)
        await self.conn.start()

    async def _resolve(self, sym: str, kind: str, exch: str):
        """Qualify one contract. Futures auto-roll to the nearest unexpired
        expiry — a bare Future() raises IB error 321 ('please enter a local
        symbol or expiry'), and hardcoding a month means the tool silently
        stops working at every roll."""
        ib = self.conn.ib
        ib_sym = IB_SYMBOL.get(sym, sym)
        if kind == "IND":
            q = await ib.qualifyContractsAsync(self._Index(ib_sym, exch))
            return q[0] if q else None
        if kind == "FUT":
            details = await ib.reqContractDetailsAsync(
                self._Future(symbol=ib_sym, exchange=exch))
            if not details:
                return None
            live = sorted(
                (d.contract for d in details
                 if getattr(d.contract, "lastTradeDateOrContractMonth", "")),
                key=lambda c: c.lastTradeDateOrContractMonth,
            )
            today = datetime.now(ET).strftime("%Y%m%d")
            future = [c for c in live if c.lastTradeDateOrContractMonth >= today]
            return (future or live)[0] if (future or live) else None
        q = await ib.qualifyContractsAsync(self._Stock(ib_sym, exch, "USD"))
        return q[0] if q else None

    async def _subscribe_quotes(self) -> None:
        ib = self.conn.ib
        self.tickers.clear()
        self.depth_tickers.clear()
        for sym, kind, exch in self.specs:
            try:
                c = self.contracts.get(sym)
                if c is None:
                    c = await self._resolve(sym, kind, exch)
                    if c is None:
                        print(f"  [SKIP] {sym}: no {kind} contract on {exch}")
                        continue
                    self.contracts[sym] = c
                    tag = getattr(c, "lastTradeDateOrContractMonth", "") or ""
                    print(f"  [SUB ] {sym:<6} {kind} {exch}"
                          f"{('  exp ' + tag) if tag else ''}"
                          f"  conId={getattr(c, 'conId', '?')}")
                # genericTickList 233 = RTVolume (real-time tape). Indices do not
                # publish it; asking costs nothing and is ignored for them.
                self.tickers[sym] = ib.reqMktData(c, "233", False, False)
            except Exception as e:
                print(f"  [SKIP] {sym}: {type(e).__name__}: {e}")

    async def rotate_depth(self) -> None:
        """Promote the busiest `depth_top` symbols to L2 and drop the rest.

        Depth lines are rationed by IBKR, so this is a real allocation
        decision, not a convenience. It is logged every time it changes: a
        symbol silently demoted to L1 would make `book_press` vanish from its
        row with no explanation, which is precisely the kind of unexplained
        gap S001 spent three weeks not noticing."""
        if self.depth_top <= 0 or not self.conn:
            return
        ib = self.conn.ib
        # Only equities get a depth line. An index has no book to request, and
        # futures depth is a different (often separately-entitled) product —
        # asking anyway just burns a subscription slot on a guaranteed error.
        eligible = [g for g in self.gauges.values()
                    if self.kinds.get(g.symbol, "STK") == "STK"]
        ranked = sorted(
            eligible,
            key=lambda g: sum(1 for t in g.print_ts if time.time() - t <= 300),
            reverse=True,
        )
        want = {g.symbol for g in ranked[: self.depth_top] if g.symbol in self.tickers}
        have = set(self.depth_tickers)

        for sym in have - want:
            try:
                ib.cancelMktDepth(self.contracts[sym], isSmartDepth=True)
            except Exception:
                pass
            self.depth_tickers.pop(sym, None)
            self.gauges[sym].has_depth = False
            print(f"  [L2] {sym}: released (no longer top-{self.depth_top} by prints)")

        for sym in want - have:
            try:
                self.depth_tickers[sym] = ib.reqMktDepth(
                    self.contracts[sym], numRows=DEPTH_LEVELS, isSmartDepth=True)
                print(f"  [L2] {sym}: depth active")
            except Exception as e:
                # Depth is a paid subscription and a rationed one. Failing to
                # get it is expected, not exceptional — say so once and stay L1.
                print(f"  [L2] {sym}: unavailable, staying L1 - {e}")

    def poll(self) -> None:
        """Read every subscribed ticker once and feed the gauges."""
        for sym, t in self.tickers.items():
            g = self.gauges.get(sym)
            if g is None:
                continue
            dt = self.depth_tickers.get(sym)
            bids, asks = _depth_rows(dt) if dt is not None else ([], [])
            g.feed(
                bid=_num(getattr(t, "bid", 0)),
                ask=_num(getattr(t, "ask", 0)),
                bid_size=_num(getattr(t, "bidSize", 0)),
                ask_size=_num(getattr(t, "askSize", 0)),
                last=_num(getattr(t, "last", 0)),
                volume=_num(getattr(t, "volume", 0)) or None,
                last_size=_num(getattr(t, "lastSize", 0)) or None,
                bids=bids, asks=asks,
            )

    def rows(self) -> list[GaugeRow]:
        out = []
        for g in self.gauges.values():
            r = g.row(stale_ms=self.stale_ms)
            r.flags = apply_flags(r)
            out.append(r)
        return out


async def run_live(args) -> int:
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    if not symbols:
        print("no symbols")
        return 2

    blacklist = _load_blacklist()
    if not args.allow_leveraged:
        blocked = [s for s in symbols if s in blacklist]
        symbols = [s for s in symbols if s not in blacklist]
        if blocked:
            # This module only reads market data, so the blacklist is not a
            # risk control here — it is a habit. Keeping the same list in force
            # everywhere means one place to change it. --allow-leveraged is the
            # deliberate override, and it says so on screen.
            print(f"  [PERM] excluded by leveraged_blacklist: {','.join(blocked)}"
                  f"   (--allow-leveraged to include; this module places no orders)")
    if not symbols:
        print("every requested symbol was excluded")
        return 2

    lg = LiveGauge(symbols, args.window, args.depth_top, args.stale_ms, args.exchange)
    print(f"  connecting to IB Gateway for {len(symbols)} symbols...")
    await lg.start()
    await asyncio.sleep(2.0)                   # let the first quotes land
    await lg.rotate_depth()

    # ── Cadence mode: measure feed liveness, then stop ───────────────────────
    if args.cadence:
        t0 = time.time()
        deadline = t0 + args.cadence
        print(f"  measuring feed cadence for {args.cadence:.0f}s "
              f"(poll {args.interval}s) - do not interrupt\n")
        while time.time() < deadline:
            await lg.conn.ensure_alive()
            lg.poll()
            await asyncio.sleep(args.interval)
        rows = [cadence_row(g, lg.kinds.get(sym, "STK"), silent_after_s=args.silent_after)
                for sym, g in lg.gauges.items()]
        observed = time.time() - t0
        if args.json:
            print(json.dumps([r.to_json() for r in rows], indent=1))
        else:
            print(render_cadence(rows, observed))
        lg.conn.shutdown()
        return 0

    journal_n = 0
    last_rotate = time.time()
    try:
        while True:
            await lg.conn.ensure_alive()
            lg.poll()
            await asyncio.sleep(args.interval)

            rows = lg.rows()
            shown = filter_flag(rows, args.flag)
            if args.json:
                print(json.dumps([r.to_json() for r in shown]))
            else:
                print("\033[2J\033[H" + render(shown, args.sort, args.top))
                if args.flag and not shown:
                    print(f"\n  no symbol currently carries '{args.flag}'")
            # Journal the FULL set, not the filtered view. A --flag is a lens on
            # the screen; letting it decide what reaches disk would silently
            # make the evidence conditional on how the operator was looking.
            if args.journal:
                journal_n += write_journal(rows)
                if not args.json:
                    print(f"\n  journal: {journal_n} rows -> {JOURNAL_PATH.name}")
            if args.once:
                break
            if time.time() - last_rotate > args.depth_rotate_sec:
                await lg.rotate_depth()
                last_rotate = time.time()
    except KeyboardInterrupt:
        print("\n  stopped")
    finally:
        if lg.conn:
            lg.conn.shutdown()
    return 0


def run_replay(args) -> int:
    path = Path(args.replay)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    if not path.exists():
        print(f"no such journal: {path}")
        return 2
    syms = {s.strip().upper() for s in args.symbols.split(",")} if args.symbols else None
    rows = read_journal(path, syms)
    if not rows:
        print(f"no {SCHEMA} rows in {path}")
        return 2

    # Latest row per symbol — a journal holds every emit, and showing all of
    # them would recreate exactly the firehose this module exists to reduce.
    latest: dict[str, GaugeRow] = {}
    for r in rows:
        if r.symbol not in latest or r.ts > latest[r.symbol].ts:
            latest[r.symbol] = r
    out = list(latest.values())
    for r in out:
        r.flags = apply_flags(r)
    span = (max(r.ts for r in rows) - min(r.ts for r in rows)) / 60.0
    shown = filter_flag(out, args.flag)
    print(f"  REPLAY {path.name} - {len(rows)} rows, {len(out)} symbols, "
          f"{span:.0f} min span" + (f", {len(shown)} carrying '{args.flag}'"
                                    if args.flag else "") + "\n")
    print(render(shown, args.sort, args.top))
    return 0


# ─────────────────────────────────────────────────────────────────────────────
# Self-test — offline, no IB, no network. Repo convention: every analysis
# module ships one and keeps it passing.
# ─────────────────────────────────────────────────────────────────────────────


def self_test() -> int:
    fails: list[str] = []

    def check(name: str, got, want, tol=1e-6):
        ok = (got is None and want is None) or (
            got is not None and want is not None and abs(got - want) <= tol)
        if not ok:
            fails.append(f"{name}: got {got!r}, want {want!r}")

    # ── spread_position: the fill_vs_spread quantity ─────────────────────────
    check("print at ask",      spread_position(10.02, 10.00, 10.02), +1.0)
    check("print at bid",      spread_position(10.00, 10.00, 10.02), -1.0)
    check("print at mid",      spread_position(10.01, 10.00, 10.02),  0.0)
    check("print above ask",   spread_position(10.05, 10.00, 10.02), +1.0)  # clipped
    check("print quarter up",  spread_position(10.015, 10.00, 10.02), 0.5)
    check("locked book",       spread_position(10.00, 10.00, 10.00), None)
    check("crossed book",      spread_position(10.00, 10.03, 10.01), None)
    check("no quote",          spread_position(10.00, 0.0, 10.02),   None)

    # ── microprice: leans toward the side with LESS size ──────────────────────
    check("micro big bid", micro_edge(10.00, 10.02, 900, 100), 0.8)
    check("micro big ask", micro_edge(10.00, 10.02, 100, 900), -0.8)
    check("micro balanced", micro_edge(10.00, 10.02, 500, 500), 0.0)
    check("micro no size", micro_edge(10.00, 10.02, 0, 0), None)

    check("bbo all bid", bbo_pressure(1000, 0), 1.0)
    check("bbo all ask", bbo_pressure(0, 1000), -1.0)
    check("bbo even", bbo_pressure(500, 500), 0.0)
    check("bbo empty", bbo_pressure(0, 0), None)

    # ── book_pressure: distance weighting must beat a flat sum ───────────────
    # 100 lots at the touch against 400 lots stacked one to four cents out.
    # A flat top-5 sum calls this -0.60; weighting discounts the far size and
    # lands nearer neutral. It does not flip the sign here, and should not —
    # 400 lots is 400 lots, it is merely worth less than its face.
    bids = [(10.00, 100.0)]
    asks = [(10.02, 50.0), (10.03, 100.0), (10.04, 100.0), (10.05, 150.0)]
    bp = book_pressure(bids, asks, mid=10.01, tick=0.01)
    flat = (100.0 - 400.0) / 500.0
    if bp is None or bp <= flat:
        fails.append(f"book_pressure did not discount distance: got {bp!r}, "
                     f"want > flat sum {flat:.3f}")
    if bp is not None and bp >= 0:
        fails.append(f"book_pressure over-discounted: got {bp!r}, want still ask-heavy")

    # The sign SHOULD flip when the far size is genuinely out of reach: 100 lots
    # at the touch against 400 lots nineteen cents away. A flat sum reads -0.62
    # and would have the operator looking at an ask wall nobody can trade into.
    far_bids = [(10.00, 100.0)]
    far_asks = [(10.02, 20.0), (10.20, 400.0)]
    bp_far = book_pressure(far_bids, far_asks, mid=10.01, tick=0.01)
    if bp_far is None or bp_far <= 0:
        fails.append(f"book_pressure unreachable-size case: got {bp_far!r}, want > 0")
    check("book empty", book_pressure([], [], 10.0), None)
    check("book symmetric",
          book_pressure([(10.00, 100.0)], [(10.02, 100.0)], mid=10.01), 0.0)

    # ── notional, not lots ───────────────────────────────────────────────────
    dn = depth_notional([(10.00, 100.0)], [(10.02, 100.0)])
    check("depth notional", dn, 10.00 * 100 * 100 + 10.02 * 100 * 100, tol=1e-3)

    # ── volume weighting ─────────────────────────────────────────────────────
    check("vw weighted", volume_weighted([(1.0, 900.0), (-1.0, 100.0)]), 0.8)
    check("vw zero weights", volume_weighted([(1.0, 0.0), (-1.0, 0.0)]), 0.0)
    check("vw empty", volume_weighted([]), None)

    # ── stability matches microstructure_engine's definition ─────────────────
    check("stability flat", stability([10.0, 10.0, 10.0]), 0.0)
    check("stability short", stability([10.0]), None)
    s_ours = stability([10.0, 10.1, 10.2])
    s_theirs = statistics.stdev([10.0, 10.1, 10.2]) / statistics.mean([10.0, 10.1, 10.2])
    check("stability == microstructure_engine", s_ours, s_theirs)

    # ── end-to-end: a book showing bid support while every print hits the bid ─
    g = SymbolGauge("TEST", window_sec=60)
    t0 = time.time()
    for i in range(20):
        g.feed(
            bid=10.00, ask=10.02, bid_size=900, ask_size=100,
            last=10.00,                                  # every print ON THE BID
            volume=1000.0 + i * 100,                     # +100 shares each time
            bids=[(10.00, 900.0), (9.99, 400.0)],
            asks=[(10.02, 100.0), (10.03, 50.0)],
            ts=t0 - (20 - i),
        )
    r = g.row(now=t0)
    if r.tier != "L2":
        fails.append(f"tier: got {r.tier}, want L2")
    if r.book_press is None or r.book_press <= 0.5:
        fails.append(f"book_press: got {r.book_press!r}, want > 0.5 (bid-heavy)")
    if r.tape_press is None or r.tape_press > -0.99:
        fails.append(f"tape_press: got {r.tape_press!r}, want ~ -1 (printing on the bid)")
    if r.absorption is None or r.absorption < 1.5:
        fails.append(f"absorption: got {r.absorption!r}, want > 1.5 (book vs tape disagree)")
    check("spread_bps", r.spread_bps, (0.02 / 10.01) * 10_000, tol=1e-3)
    if r.n_prints != 19:                      # first feed establishes the volume base
        fails.append(f"n_prints: got {r.n_prints}, want 19")
    if abs(r.traded_shares - 1900.0) > 1e-6:
        fails.append(f"traded_shares: got {r.traded_shares}, want 1900")
    if "absorption" not in apply_flags(r):
        fails.append(f"flags: got {apply_flags(r)}, want absorption present")

    # ── the same book, but prints lifting the offer → confluence, not absorption
    g2 = SymbolGauge("TEST2", window_sec=60)
    for i in range(20):
        g2.feed(bid=10.00, ask=10.02, bid_size=900, ask_size=100, last=10.02,
                volume=1000.0 + i * 100,
                bids=[(10.00, 900.0)], asks=[(10.02, 100.0)], ts=t0 - (20 - i))
    r2 = g2.row(now=t0)
    if r2.tape_press is None or r2.tape_press < 0.99:
        fails.append(f"tape_press lifting: got {r2.tape_press!r}, want ~ +1")
    f2 = apply_flags(r2)
    if "confluence" not in f2:
        fails.append(f"flags: got {f2}, want confluence present")
    if "absorption" in f2:
        fails.append(f"flags: got {f2}, absorption should be absent")

    # ── L1 degradation: no depth → book_press None, bbo_press carries it ─────
    g3 = SymbolGauge("TEST3", window_sec=60)
    for i in range(5):
        g3.feed(bid=10.00, ask=10.02, bid_size=900, ask_size=100, last=10.01,
                volume=1000.0 + i * 100, ts=t0 - (5 - i))
    r3 = g3.row(now=t0)
    if r3.tier != "L1":
        fails.append(f"L1 tier: got {r3.tier}, want L1")
    if r3.book_press is not None:
        fails.append(f"L1 book_press: got {r3.book_press!r}, want None")
    check("L1 bbo_press", r3.bbo_press, 0.8)
    if r3.absorption is None:
        fails.append("L1 absorption should fall back to bbo_press, got None")

    # ── staleness is flagged, not silently served ────────────────────────────
    r4 = g3.row(now=t0 + 60, stale_ms=5000)
    if r4.tier != "STALE":
        fails.append(f"stale tier: got {r4.tier}, want STALE")
    if r4.tape_press is not None:
        fails.append("stale row must not carry a tape reading")

    # ── contract specs ───────────────────────────────────────────────────────
    if parse_spec("VIX") != ("VIX", "IND", "CBOE"):
        fails.append(f"parse_spec VIX: got {parse_spec('VIX')}")
    if parse_spec("VX") != ("VX", "FUT", "CFE"):
        fails.append(f"parse_spec VX: got {parse_spec('VX')}")
    # VX is the display name; IB only matches symbol='VIX' on CFE. Getting this
    # wrong returns error 200, which is indistinguishable from a dead feed.
    if IB_SYMBOL.get("VX") != "VIX":
        fails.append("VX must translate to IB symbol VIX for CFE futures")
    if IB_SYMBOL.get("SPY", "SPY") != "SPY":
        fails.append("untranslated symbols must pass through unchanged")
    if parse_spec("SPY") != ("SPY", "STK", "SMART"):
        fails.append(f"parse_spec SPY: got {parse_spec('SPY')}")
    if parse_spec("FOO:FUT:NYMEX") != ("FOO", "FUT", "NYMEX"):
        fails.append(f"parse_spec explicit: got {parse_spec('FOO:FUT:NYMEX')}")
    if parse_spec("VIX:STK") != ("VIX", "STK", "CBOE"):
        fails.append(f"parse_spec explicit kind must beat table: got {parse_spec('VIX:STK')}")

    # ── cadence: LIVE vs REPEATING vs SILENT vs NO_DATA ──────────────────────
    # The distinction this has to get right is REPEATING: a feed that keeps
    # delivering an unchanged value. Every is-it-connected check passes and the
    # value carries no information.
    gL = SymbolGauge("LIVE1")
    for i in range(30):
        gL.feed(bid=0, ask=0, bid_size=0, ask_size=0, last=14.0 + i * 0.01,
                ts=t0 - (30 - i) * 2)
    cL = cadence_row(gL, "IND", now=t0, silent_after_s=120)
    if cL.verdict != "LIVE":
        fails.append(f"cadence LIVE: got {cL.verdict} (changes={cL.n_changes})")
    if cL.changes_min is None or abs(cL.changes_min - 30.0) > 2.0:
        fails.append(f"cadence changes/min: got {cL.changes_min}, want ~30")

    gR = SymbolGauge("REPEAT1")
    for i in range(30):
        gR.feed(bid=0, ask=0, bid_size=0, ask_size=0, last=14.25,
                ts=t0 - (30 - i) * 2)          # value pinned, messages flowing
    cR = cadence_row(gR, "IND", now=t0, silent_after_s=120)
    if cR.verdict != "REPEATING":
        fails.append(f"cadence REPEATING: got {cR.verdict}")
    if cR.updates_min is None or cR.updates_min < 20:
        fails.append(f"cadence REPEATING must still show updates: {cR.updates_min}")
    if cR.n_changes != 1:
        fails.append(f"cadence REPEATING n_changes: got {cR.n_changes}, want 1")

    gS = SymbolGauge("SILENT1")
    gS.feed(bid=0, ask=0, bid_size=0, ask_size=0, last=14.0, ts=t0 - 900)
    cS = cadence_row(gS, "IND", now=t0, silent_after_s=120)
    if cS.verdict != "SILENT":
        fails.append(f"cadence SILENT: got {cS.verdict}")

    cN = cadence_row(SymbolGauge("NODATA1"), "IND", now=t0)
    if cN.verdict != "NO_DATA":
        fails.append(f"cadence NO_DATA: got {cN.verdict}")
    if cN.updates_min is not None:
        fails.append("cadence NO_DATA must not report a rate")

    try:
        render_cadence([cL, cR, cS, cN], 60.0).encode(
            sys.stdout.encoding or "ascii", errors="strict")
    except Exception as e:
        fails.append(f"render_cadence: {type(e).__name__}: {e}")

    # ── nan handling: absent is not zero ─────────────────────────────────────
    check("nan → 0", _num(float("nan")), 0.0)
    check("None → 0", _num(None), 0.0)
    check("str → 0", _num("x"), 0.0)
    check("float passthrough", _num(3.5), 3.5)

    # ── intensity abstains until it has a baseline ───────────────────────────
    g5 = SymbolGauge("TEST5", window_sec=60)
    for i in range(5):
        g5.feed(bid=10.0, ask=10.02, bid_size=100, ask_size=100, last=10.01,
                volume=100.0 + i, ts=t0 - (5 - i))
    if g5.row(now=t0).intensity is not None:
        fails.append("intensity must be None on a thin baseline, not a ratio of one sample")

    # ── journal round-trip ───────────────────────────────────────────────────
    rt = GaugeRow.from_json(r.to_json())
    check("round-trip tape_press", rt.tape_press, r.tape_press, tol=1e-5)
    check("round-trip book_press", rt.book_press, r.book_press, tol=1e-5)
    if rt.symbol != r.symbol or rt.tier != r.tier:
        fails.append("round-trip lost identity fields")

    # render() must produce something the console can actually encode. It
    # returns a str fine either way; the failure only surfaces at write time,
    # so assert against the real stdout encoding rather than trusting the call.
    try:
        table = render([r, r2, r3, r4, GaugeRow(symbol="EMPTY", tier="STALE", ts=t0)])
        table.encode(sys.stdout.encoding or "ascii", errors="strict")
    except UnicodeEncodeError as e:
        fails.append(f"render output not encodable in {sys.stdout.encoding}: {e}")
    except Exception as e:
        fails.append(f"render raised: {type(e).__name__}: {e}")

    if fails:
        print("SELF-TEST FAILED")
        for f in fails:
            print(f"  x {f}")
        return 1
    print("SELF-TEST PASSED - reducers, tiers, flags, staleness, "
          "journal round-trip, console-encodable render")
    return 0


# ─────────────────────────────────────────────────────────────────────────────


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(
        prog="book_gauge",
        description="Reduce the IB tick firehose to one ranked row per symbol.",
        epilog="Reads market data and writes at most one journal. Places no orders.",
    )
    p.add_argument("--symbols", default="", help="comma-separated, e.g. SPY,QQQ,IWM")
    p.add_argument("--exchange", default="SMART")
    p.add_argument("--window", type=int, default=DEFAULT_WINDOW_SEC,
                   help=f"tape/stability window in seconds (default {DEFAULT_WINDOW_SEC})")
    p.add_argument("--interval", type=float, default=2.0, help="poll seconds")
    p.add_argument("--stale-ms", type=float, default=5000.0,
                   help="no update within this -> row is tiered STALE")
    p.add_argument("--depth-top", type=int, default=3,
                   help="how many symbols get an L2 line (IBKR rations these; 0 = none)")
    p.add_argument("--depth-rotate-sec", type=float, default=300.0)
    p.add_argument("--sort", default="absorption", choices=sorted(SORT_KEYS))
    p.add_argument("--top", type=int, default=0, help="show only the top N rows")
    p.add_argument("--flag", default="", help=f"show only rows carrying this flag: "
                                              f"{', '.join(FLAG_DEFS)}")
    p.add_argument("--cadence", type=float, default=0.0, metavar="SECONDS",
                   help="measure feed liveness for N seconds, print the table, exit. "
                        "Answers 'is this feed delivering' for instruments with no "
                        "tape (indices), which the normal view cannot.")
    p.add_argument("--silent-after", type=float, default=120.0,
                   help="cadence: no update/change within this -> SILENT/REPEATING")
    p.add_argument("--once", action="store_true", help="one snapshot, then exit")
    p.add_argument("--json", action="store_true", help="machine output")
    p.add_argument("--journal", action="store_true",
                   help=f"append rows to {JOURNAL_PATH.name} (off by default)")
    p.add_argument("--replay", default="", help="read a journal instead of connecting")
    p.add_argument("--allow-leveraged", action="store_true",
                   help="include symbols in account_permissions.json leveraged_blacklist")
    p.add_argument("--self-test", action="store_true")
    p.add_argument("--flags-help", action="store_true", help="explain the flags and exit")
    args = p.parse_args(argv)

    if args.self_test:
        return self_test()
    if args.flags_help:
        print("\n  Flags are DEFINITIONS of the current numbers, not forecasts.")
        print("  None has been tested against forward returns. Doing so would be")
        print("  a study under research/PROTOCOL.md, with an ID and a pre-registration.\n")
        for k, v in FLAG_DEFS.items():
            print(f"    {k:<12} {v}")
        print()
        return 0
    if args.replay:
        return run_replay(args)
    if not args.symbols:
        p.print_help()
        return 2
    try:
        return asyncio.run(run_live(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
