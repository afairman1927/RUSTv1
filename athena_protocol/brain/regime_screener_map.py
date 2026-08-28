"""
Regime → Sector Screener Mapping  ·  "Storm Truck Distance Dial"
════════════════════════════════════════════════════════════════════════════

Maps the international regime call (IntlRegime + _STRESS_RANK 0-5) onto the
parameters that drive `sector_volatility_screener.run_screener()`.

The metaphor, made literal:

    rank 0  GLOBAL_RISK_ON      clear skies       — drive wide, scan broad
    rank 1  US_LEADERSHIP       building cells    — stay close, US-centric
    rank 1  RECOVERY_RALLY      storm passing     — chase the tail
    rank 2  GLOBAL_DECOUPLE     scattered cells   — narrow, pick your storm
    rank 3  USD_STRESS          rotation starting — back off, drop the EM plays
    rank 4  FLIGHT_TO_QUALITY   wall cloud        — large caps only, defensives
    rank 4  CORRELATION_BREAK   no visibility     — instruments disagree, crawl
    rank 5  GLOBAL_STRESS       wedge on ground   — park the truck, film it
    ---     UNKNOWN             sensors dark      — do not move

DESIGN RULES (deliberate, do not "optimize" away)
-------------------------------------------------
1. FAIL CLOSED. UNKNOWN and GLOBAL_STRESS never enable live signals. This
   mirrors `_evidence_is_degenerate()` in international_regime_tracker.py,
   which is correct safety behaviour, not a bug.
2. THE INTL VETO IS ABSOLUTE. If the tracker's TradingProfile says
   `enable_trading=False`, live signals are off regardless of what the
   screener profile says. `resolve()` enforces this. There is no override.
3. RATCHET IN FAST, OUT SLOW is the tracker's job, not ours. We are a pure
   function of the regime it publishes. No state, no hysteresis here.

This module is pure stdlib + the local IntlRegime enum. It imports nothing
from ib_insync and can be unit-tested with no IB Gateway running.

Self-test:  python -m brain.regime_screener_map
            python brain/regime_screener_map.py --table
"""

from __future__ import annotations

import argparse
import json
import os
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Optional

from intl_regime_profile import (  # noqa: E402
    IntlRegime,
    TradingProfile,
    rank,
    describe,
    regime_from_payload,
    profile_from_payload,
)

# ── Mirror resolution ────────────────────────────────────────────────────────
# There are two stacks on this machine and only one of them is alive.
#   v1  athena_protocol/intl_regime_profile.json          — dead since 2026-06-04
#   v2  athena_protocol/RUSTv2/intl_regime_profile.json   — the live system
# Resolve to the live one by default. Explicit override always wins.
#
# CRITICAL: a stale mirror is a DARK SENSOR, not a regime call. The v1 mirror
# still says GLOBAL_RISK_ON-adjacent things from June; trusting it would be
# exactly the failure this whole system is built to refuse. Anything older
# than MAX_MIRROR_AGE_SEC is forced to UNKNOWN regardless of what it contains.

_HERE = Path(__file__).resolve().parent          # .../<stack>/brain
_STACK_ROOT = _HERE.parent                        # .../<stack>

# Tracker republishes every REFRESH_SEC (default 10s). 120s = 12 missed ticks.
MAX_MIRROR_AGE_SEC = float(os.getenv("ATHENA_MIRROR_MAX_AGE_SEC", "120"))


def _mirror_candidates() -> list[Path]:
    """Search order for the regime mirror, most-authoritative first."""
    out: list[Path] = []
    env = os.getenv("ATHENA_REGIME_MIRROR")
    if env:
        out.append(Path(env))
    out.extend([
        _STACK_ROOT / "RUSTv2" / "intl_regime_profile.json",  # v1/brain → v2
        _STACK_ROOT / "intl_regime_profile.json",             # own stack
        _HERE.parent.parent / "RUSTv2" / "intl_regime_profile.json",
    ])
    seen, uniq = set(), []
    for p in out:
        rp = str(p)
        if rp not in seen:
            seen.add(rp)
            uniq.append(p)
    return uniq


def resolve_mirror_path() -> Optional[Path]:
    """First existing mirror in search order, preferring the freshest if both exist."""
    existing = [p for p in _mirror_candidates() if p.is_file()]
    if not existing:
        return None
    env = os.getenv("ATHENA_REGIME_MIRROR")
    if env and Path(env).is_file():
        return Path(env)
    return max(existing, key=lambda p: p.stat().st_mtime)


def mirror_age_sec(path: Path) -> float:
    """Seconds since the mirror was last written, by its own `ts` field if present."""
    try:
        payload = json.loads(path.read_text())
        ts = float(payload.get("ts", 0.0))
        if ts > 0:
            return max(0.0, time.time() - ts)
    except Exception:
        pass
    try:
        return max(0.0, time.time() - path.stat().st_mtime)
    except Exception:
        return float("inf")

# ── Sector vocabulary ────────────────────────────────────────────────────────
# Must match the values in sector_volatility_screener.INDUSTRY_MAP.
TECHNOLOGY      = "technology"
FINANCIALS      = "financial-services"
ENERGY          = "energy"
MATERIALS       = "basic-materials"
HEALTHCARE      = "healthcare"
CONS_CYCLICAL   = "consumer-cyclical"
CONS_DEFENSIVE  = "consumer-defensive"
COMMUNICATIONS  = "communication-services"
INDUSTRIALS     = "industrials"
UTILITIES       = "utilities"
REAL_ESTATE     = "real-estate"

ALL_SECTORS = [
    TECHNOLOGY, FINANCIALS, ENERGY, MATERIALS, HEALTHCARE, CONS_CYCLICAL,
    CONS_DEFENSIVE, COMMUNICATIONS, INDUSTRIALS, UTILITIES, REAL_ESTATE,
]

# Defensive complex — what you want when the tape is coming apart.
DEFENSIVES = [UTILITIES, CONS_DEFENSIVE, HEALTHCARE]
# High-beta complex — what works when there is a synchronized bid.
HIGH_BETA  = [TECHNOLOGY, CONS_CYCLICAL, COMMUNICATIONS, FINANCIALS]
# Dollar/EM sensitive — first to break when DXY surges.
USD_FRAGILE = [MATERIALS, ENERGY, INDUSTRIALS]


# ── Screener profile ─────────────────────────────────────────────────────────

@dataclass
class ScreenerProfile:
    """Every knob `run_screener()` takes, plus regime-aware sector shaping."""

    # -- direct run_screener() arguments ------------------------------------
    min_market_cap: float = 200_000_000.0
    min_relative_volume: float = 1.5
    max_symbols: int = 250
    top_sectors: int = 3
    top_n: int = 15

    # -- scan-code priority, tried in order until one returns rows ----------
    # Calm tape: hunt implied vol. Stressed tape: hunt where the volume and
    # the damage actually is.
    scan_codes: list[str] = field(default_factory=lambda: [
        "HIGH_OPT_IMP_VOLAT", "HOT_BY_OPT_VOLUME", "HOT_BY_VOLUME", "TOP_PERC_GAIN",
    ])

    # -- regime-aware sector shaping ----------------------------------------
    sector_bias: list[str] = field(default_factory=list)   # rank boost
    sector_avoid: list[str] = field(default_factory=list)  # hard exclude
    bias_weight: float = 1.25   # multiplier applied to biased sectors' scores

    # -- safety --------------------------------------------------------------
    enable_live_signals: bool = True
    max_live_candidates: int = 3

    # -- operator-facing ------------------------------------------------------
    posture: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def screener_kwargs(self) -> dict[str, Any]:
        """Exactly the kwargs `sector_volatility_screener.run_screener()` wants."""
        return {
            "min_mcap":    self.min_market_cap,
            "min_rv":      self.min_relative_volume,
            "top_n":       self.top_n,
            "top_sectors": self.top_sectors,
            "max_symbols": self.max_symbols,
        }


# ── The dial ─────────────────────────────────────────────────────────────────
# One profile per regime. Ordered by stress rank so the ratchet is readable
# top-to-bottom.

SCREENER_PROFILES: dict[IntlRegime, ScreenerProfile] = {

    # ── rank 0 ── clear skies ────────────────────────────────────────────────
    IntlRegime.GLOBAL_RISK_ON: ScreenerProfile(
        min_market_cap=200_000_000,
        min_relative_volume=1.5,
        max_symbols=250,
        top_sectors=4,
        top_n=15,
        scan_codes=["HIGH_OPT_IMP_VOLAT", "HOT_BY_OPT_VOLUME", "HOT_BY_VOLUME", "TOP_PERC_GAIN"],
        sector_bias=HIGH_BETA,
        sector_avoid=[],
        enable_live_signals=True,
        max_live_candidates=3,
        posture="WIDE",
        note="Synchronized bid. Widest scan, smallest caps allowed, high-beta favoured.",
    ),

    # ── rank 1 ── building cells, US-centric ─────────────────────────────────
    IntlRegime.US_LEADERSHIP: ScreenerProfile(
        min_market_cap=500_000_000,
        min_relative_volume=1.6,
        max_symbols=200,
        top_sectors=3,
        top_n=12,
        scan_codes=["HIGH_OPT_IMP_VOLAT", "HOT_BY_OPT_VOLUME", "HOT_BY_VOLUME", "TOP_PERC_GAIN"],
        sector_bias=[TECHNOLOGY, COMMUNICATIONS, CONS_CYCLICAL],
        sector_avoid=[MATERIALS],
        enable_live_signals=True,
        max_live_candidates=3,
        posture="WIDE",
        note="US outperforming, DXY firm. Domestic growth favoured, materials sidelined.",
    ),

    # ── rank 1 ── storm passing, chase the tail ──────────────────────────────
    IntlRegime.RECOVERY_RALLY: ScreenerProfile(
        min_market_cap=300_000_000,
        min_relative_volume=1.8,
        max_symbols=220,
        top_sectors=3,
        top_n=12,
        scan_codes=["HOT_BY_OPT_VOLUME", "HIGH_OPT_IMP_VOLAT", "TOP_PERC_GAIN", "HOT_BY_VOLUME"],
        sector_bias=[FINANCIALS, ENERGY, CONS_CYCLICAL, INDUSTRIALS],
        sector_avoid=[UTILITIES],
        enable_live_signals=True,
        max_live_candidates=3,
        posture="CLOSE",
        note="Bouncing off stress. Beaten-down cyclicals lead; defensives lag the turn.",
    ),

    # ── rank 2 ── scattered cells, pick your storm ───────────────────────────
    IntlRegime.GLOBAL_DECOUPLE: ScreenerProfile(
        min_market_cap=1_000_000_000,
        min_relative_volume=2.0,
        max_symbols=180,
        top_sectors=2,
        top_n=10,
        scan_codes=["HIGH_OPT_IMP_VOLAT", "HOT_BY_OPT_VOLUME", "HOT_BY_VOLUME"],
        sector_bias=[],
        sector_avoid=[],
        enable_live_signals=True,
        max_live_candidates=2,
        posture="NARROW",
        note="Regional dispersion. Fewer sectors, higher conviction, no directional bias.",
    ),

    # ── rank 3 ── rotation starting, back off ────────────────────────────────
    IntlRegime.USD_STRESS: ScreenerProfile(
        min_market_cap=2_000_000_000,
        min_relative_volume=2.2,
        max_symbols=150,
        top_sectors=2,
        top_n=8,
        scan_codes=["HIGH_OPT_IMP_VOLAT", "HOT_BY_OPT_VOLUME", "TOP_PERC_LOSE", "HOT_BY_VOLUME"],
        sector_bias=[HEALTHCARE, CONS_DEFENSIVE, TECHNOLOGY],
        sector_avoid=USD_FRAGILE,
        enable_live_signals=True,
        max_live_candidates=2,
        posture="BACK_OFF",
        note="DXY surging, EM bleeding. Commodity and industrial complex excluded outright.",
    ),

    # ── rank 4 ── wall cloud ─────────────────────────────────────────────────
    IntlRegime.FLIGHT_TO_QUALITY: ScreenerProfile(
        min_market_cap=5_000_000_000,
        min_relative_volume=2.5,
        max_symbols=120,
        top_sectors=2,
        top_n=6,
        scan_codes=["HIGH_OPT_IMP_VOLAT", "TOP_PERC_LOSE", "HOT_BY_OPT_VOLUME"],
        sector_bias=DEFENSIVES,
        sector_avoid=[ENERGY, MATERIALS, CONS_CYCLICAL, REAL_ESTATE],
        enable_live_signals=True,
        max_live_candidates=1,
        posture="BACK_OFF",
        note="Bonds bid, equities offered. Mega-cap defensives only, single live candidate.",
    ),

    # ── rank 4 ── no visibility, instruments disagree ────────────────────────
    IntlRegime.CORRELATION_BREAK: ScreenerProfile(
        min_market_cap=10_000_000_000,
        min_relative_volume=3.0,
        max_symbols=100,
        top_sectors=1,
        top_n=5,
        scan_codes=["HIGH_OPT_IMP_VOLAT", "TOP_PERC_LOSE"],
        sector_bias=DEFENSIVES,
        sector_avoid=[ENERGY, MATERIALS, CONS_CYCLICAL, REAL_ESTATE, FINANCIALS],
        enable_live_signals=False,
        max_live_candidates=0,
        posture="OBSERVE",
        note=(
            "USD stopped hedging equities. The diversification assumption under the "
            "book is breaking and cross-asset signals cannot be trusted. Report only."
        ),
    ),

    # ── rank 5 ── wedge on the ground. park the truck ────────────────────────
    IntlRegime.GLOBAL_STRESS: ScreenerProfile(
        min_market_cap=10_000_000_000,
        min_relative_volume=3.0,
        max_symbols=80,
        top_sectors=1,
        top_n=5,
        scan_codes=["TOP_PERC_LOSE", "HIGH_OPT_IMP_VOLAT"],
        sector_bias=DEFENSIVES,
        sector_avoid=[s for s in ALL_SECTORS if s not in DEFENSIVES],
        enable_live_signals=False,
        max_live_candidates=0,
        posture="PARKED",
        note="Synchronous global selloff. Observation only — this is the data you want, not the trade.",
    ),

    # ── sensors dark ─────────────────────────────────────────────────────────
    IntlRegime.UNKNOWN: ScreenerProfile(
        min_market_cap=10_000_000_000,
        min_relative_volume=3.0,
        max_symbols=50,
        top_sectors=1,
        top_n=5,
        scan_codes=["HIGH_OPT_IMP_VOLAT"],
        sector_bias=[],
        sector_avoid=[],
        enable_live_signals=False,
        max_live_candidates=0,
        posture="DARK",
        note="Regime tracker has no usable evidence. Fail closed — never trade a dark sensor.",
    ),
}


# ── Resolution ───────────────────────────────────────────────────────────────

def profile_for(regime: IntlRegime) -> ScreenerProfile:
    """Return a *copy* of the screener profile for a regime."""
    base = SCREENER_PROFILES.get(regime, SCREENER_PROFILES[IntlRegime.UNKNOWN])
    return ScreenerProfile(**asdict(base))


def resolve(
    regime: IntlRegime,
    trading_profile: Optional[TradingProfile] = None,
) -> ScreenerProfile:
    """Screener profile for `regime`, with the intl tracker's veto applied.

    RULE 2: if the tracker published `enable_trading=False` (its kill switch),
    live signals are forced off here too. The screener may still produce a
    read-only report — looking is always allowed, acting is not.
    """
    prof = profile_for(regime)

    if trading_profile is not None and not trading_profile.enable_trading:
        prof.enable_live_signals = False
        prof.max_live_candidates = 0
        prof.posture = "VETOED"
        prof.note = (
            f"{prof.note}  [INTL VETO: tracker published enable_trading=False — "
            f"live signals forced off, report only.]"
        )

    # Belt and braces: an empty allowed_sides list is the tracker's other
    # kill-switch expression. Honour it identically.
    if trading_profile is not None and not trading_profile.allowed_sides:
        prof.enable_live_signals = False
        prof.max_live_candidates = 0
        if "INTL VETO" not in prof.note:
            prof.posture = "VETOED"
            prof.note = f"{prof.note}  [INTL VETO: allowed_sides is empty — report only.]"

    return prof


def from_mirror(path: Optional[Path] = None) -> tuple[IntlRegime, ScreenerProfile, dict]:
    """Read the live regime mirror and resolve a screener profile from it.

    Returns (regime, screener_profile, meta). Fails closed to UNKNOWN when the
    mirror is absent, unreadable, OR STALE. Staleness is not a soft warning —
    a mirror nobody is updating is a dead sensor, and we do not trade dead
    sensors. This mirrors `_evidence_is_degenerate()` in the tracker.
    """
    mpath = path or resolve_mirror_path()

    if mpath is None or not mpath.is_file():
        return (
            IntlRegime.UNKNOWN,
            resolve(IntlRegime.UNKNOWN, None),
            {"mirror_path": str(mpath) if mpath else None,
             "error": "no mirror found — failing closed to UNKNOWN",
             "searched": [str(p) for p in _mirror_candidates()]},
        )

    try:
        payload = json.loads(mpath.read_text())
    except Exception as e:
        return (
            IntlRegime.UNKNOWN,
            resolve(IntlRegime.UNKNOWN, None),
            {"mirror_path": str(mpath),
             "error": f"mirror unreadable ({e}) — failing closed to UNKNOWN"},
        )

    age = mirror_age_sec(mpath)
    stale = age > MAX_MIRROR_AGE_SEC

    regime = regime_from_payload(payload)
    tprof = profile_from_payload(payload)

    meta: dict[str, Any] = {
        "mirror_path": str(mpath),
        "age_sec": round(age, 1),
        "stale": stale,
        "max_age_sec": MAX_MIRROR_AGE_SEC,
        "seq": payload.get("seq"),
        "published_regime": regime.value,
        "payload": payload,
    }

    if stale:
        prof = resolve(IntlRegime.UNKNOWN, None)
        prof.posture = "STALE"
        prof.note = (
            f"Mirror at {mpath} is {age/60:.1f} min old (limit "
            f"{MAX_MIRROR_AGE_SEC:.0f}s). It last published "
            f"{regime.value!r} — IGNORED. A mirror nobody is updating is a "
            f"dead sensor. Is the tracker running?"
        )
        meta["effective_regime"] = IntlRegime.UNKNOWN.value
        return IntlRegime.UNKNOWN, prof, meta

    meta["effective_regime"] = regime.value
    return regime, resolve(regime, tprof), meta


# ── Operator view ────────────────────────────────────────────────────────────

_COLS = ("rank", "regime", "posture", "live", "mcap", "minRV", "sectors", "topN", "scan[0]")


def dial_table() -> str:
    """Render the whole dial as a table — the operator's one-glance reference."""
    rows = sorted(
        SCREENER_PROFILES.items(),
        key=lambda kv: (rank(kv[0]), kv[0].value),
    )
    out = [
        f"{'rk':>3}  {'REGIME':<20} {'POSTURE':<9} {'LIVE':<5} "
        f"{'MIN MCAP':>10} {'RV':>5} {'SEC':>4} {'TOPN':>5}  SCAN[0]",
        "─" * 104,
    ]
    for reg, p in rows:
        mcap = (
            f"${p.min_market_cap/1e9:.0f}B" if p.min_market_cap >= 1e9
            else f"${p.min_market_cap/1e6:.0f}M"
        )
        out.append(
            f"{rank(reg):>3}  {reg.value:<20} {p.posture:<9} "
            f"{('YES' if p.enable_live_signals else 'no'):<5} "
            f"{mcap:>10} {p.min_relative_volume:>5.1f} "
            f"{p.top_sectors:>4} {p.top_n:>5}  {p.scan_codes[0]}"
        )
    return "\n".join(out)


def _self_test() -> int:
    """Assert the dial actually ratchets. Returns process exit code."""
    failures: list[str] = []

    ordered = sorted(SCREENER_PROFILES.items(), key=lambda kv: rank(kv[0]))
    tradeable = [(r, p) for r, p in ordered if rank(r) >= 0]

    # 1. Fail-closed invariants.
    for reg in (IntlRegime.UNKNOWN, IntlRegime.GLOBAL_STRESS, IntlRegime.CORRELATION_BREAK):
        if SCREENER_PROFILES[reg].enable_live_signals:
            failures.append(f"{reg.value} must never enable live signals")
        if SCREENER_PROFILES[reg].max_live_candidates != 0:
            failures.append(f"{reg.value} must have max_live_candidates == 0")

    # 2. Monotonicity: as stress rises, we must not get more permissive.
    prev_rank, prev = None, None
    for reg, p in tradeable:
        r = rank(reg)
        if prev is not None and r > prev_rank:
            if p.min_market_cap < prev.min_market_cap:
                failures.append(
                    f"min_market_cap loosened going {prev_rank}->{r} at {reg.value}"
                )
            if p.min_relative_volume < prev.min_relative_volume:
                failures.append(
                    f"min_relative_volume loosened going {prev_rank}->{r} at {reg.value}"
                )
            if p.max_symbols > prev.max_symbols:
                failures.append(f"max_symbols widened going {prev_rank}->{r} at {reg.value}")
            if p.max_live_candidates > prev.max_live_candidates:
                failures.append(
                    f"max_live_candidates widened going {prev_rank}->{r} at {reg.value}"
                )
        if prev is None or r > prev_rank:
            prev_rank, prev = r, p

    # 3. Every regime in the enum has a profile.
    for reg in IntlRegime:
        if reg not in SCREENER_PROFILES:
            failures.append(f"no screener profile defined for {reg.value}")

    # 4. Sector vocabulary is valid.
    for reg, p in SCREENER_PROFILES.items():
        for s in list(p.sector_bias) + list(p.sector_avoid):
            if s not in ALL_SECTORS:
                failures.append(f"{reg.value}: unknown sector key {s!r}")
        overlap = set(p.sector_bias) & set(p.sector_avoid)
        if overlap:
            failures.append(f"{reg.value}: sector in both bias and avoid: {sorted(overlap)}")

    # 5. The intl veto actually vetoes.
    vetoed = resolve(
        IntlRegime.GLOBAL_RISK_ON,
        TradingProfile(enable_trading=False),
    )
    if vetoed.enable_live_signals or vetoed.max_live_candidates != 0:
        failures.append("intl veto (enable_trading=False) did not disable live signals")

    empty_sides = resolve(
        IntlRegime.GLOBAL_RISK_ON,
        TradingProfile(enable_trading=True, allowed_sides=[]),
    )
    if empty_sides.enable_live_signals:
        failures.append("intl veto (allowed_sides=[]) did not disable live signals")

    # 6. profile_for returns a copy, not the shared object.
    a = profile_for(IntlRegime.GLOBAL_RISK_ON)
    a.min_market_cap = -1
    if SCREENER_PROFILES[IntlRegime.GLOBAL_RISK_ON].min_market_cap == -1:
        failures.append("profile_for() leaked a reference to the shared profile")

    print(dial_table())
    print()
    if failures:
        print(f"SELF-TEST FAILED — {len(failures)} problem(s):")
        for f in failures:
            print(f"  ✗ {f}")
        return 1
    print(f"SELF-TEST PASSED — {len(SCREENER_PROFILES)} profiles, dial ratchets correctly.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Regime → screener dial")
    ap.add_argument("--table", action="store_true", help="print the dial table only")
    ap.add_argument("--regime", type=str, help="resolve a single regime by name")
    ap.add_argument("--mirror", action="store_true", help="resolve from the live mirror")
    ap.add_argument("--mirror-path", type=str, default=None,
                    help="explicit path to intl_regime_profile.json (overrides search)")
    ap.add_argument("--json", action="store_true", help="emit JSON")
    args = ap.parse_args()

    if args.table:
        print(dial_table())
        return 0

    if args.mirror:
        reg, prof, meta = from_mirror(Path(args.mirror_path) if args.mirror_path else None)
        if args.json:
            print(json.dumps(
                {"regime": reg.value, "stress_rank": rank(reg),
                 "screener_profile": prof.to_dict(), "mirror": meta},
                indent=2,
            ))
        else:
            age = meta.get("age_sec")
            age_s = "unknown" if age is None else (
                f"{age:.0f}s" if age < 120 else f"{age/60:.1f} min"
            )
            flag = "  ** STALE **" if meta.get("stale") else ""
            print(f"mirror      : {meta.get('mirror_path')}")
            print(f"age         : {age_s}{flag}")
            print(f"seq         : {meta.get('seq')}")
            if meta.get("error"):
                print(f"error       : {meta['error']}")
            if meta.get("stale"):
                print(f"published   : {meta.get('published_regime')}  (ignored — stale)")
            print(f"regime      : {reg.value}  (rank {rank(reg)})")
            print(f"description : {describe(reg)}")
            print(f"posture     : {prof.posture}")
            print(f"live signals: {'ENABLED' if prof.enable_live_signals else 'OFF'}")
            print(f"note        : {prof.note}")
        return 0

    if args.regime:
        try:
            reg = IntlRegime(args.regime.upper())
        except ValueError:
            print(f"unknown regime {args.regime!r}. valid: "
                  f"{', '.join(r.value for r in IntlRegime)}")
            return 2
        prof = profile_for(reg)
        if args.json:
            print(json.dumps(
                {"regime": reg.value, "stress_rank": rank(reg),
                 "screener_profile": prof.to_dict(),
                 "screener_kwargs": prof.screener_kwargs()},
                indent=2,
            ))
        else:
            print(f"{reg.value}  (rank {rank(reg)})  posture={prof.posture}")
            print(f"  {describe(reg)}")
            print(f"  live signals : {'ENABLED' if prof.enable_live_signals else 'OFF'}")
            print(f"  kwargs       : {prof.screener_kwargs()}")
            print(f"  scan codes   : {prof.scan_codes}")
            print(f"  bias         : {prof.sector_bias or '—'}")
            print(f"  avoid        : {prof.sector_avoid or '—'}")
            print(f"  note         : {prof.note}")
        return 0

    return _self_test()


if __name__ == "__main__":
    raise SystemExit(main())
