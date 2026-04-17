"""
Athena Premarket Volatility Scanner — finds small/mid-cap and leveraged mini-ETF
candidates with similar premium profiles to TQQQ for the directional pivot strategy.

Criteria:
  - NO large caps (market cap < $10B)
  - Leveraged mini-ETFs (2x/3x) — these have the volatility we need
  - Mid/small caps that are REALLY volatile (high annualized vol)
  - Similar premium range to TQQQ options (~$0.20-$2.00 per contract)
  - Active options chains (sufficient O/I and volume)
  - High relative volume (premarket activity signal)

Usage:
  python premarket_scanner.py                    # Full scan
  python premarket_scanner.py --max-price 80     # Filter by underlying price
  python premarket_scanner.py --min-vol 0.50     # Minimum annualized volatility
  python premarket_scanner.py --json             # JSON output for Rust ingestion
"""

import argparse
import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import requests
import yfinance as yf
from dotenv import load_dotenv

load_dotenv()

ALPACA_API_KEY = os.getenv("ALPACA_API_KEY", "")
ALPACA_SECRET_KEY = os.getenv("ALPACA_SECRET_KEY", "")
ALPACA_DATA_FEED = os.getenv("ALPACA_DATA_FEED", "opra").strip().lower()
MARKET_DATA_BASE_URL = "https://data.alpaca.markets"

# ══════════════════════════════════════════════════════════════════
# LEVERAGED ETF UNIVERSE — these have the vol profile we want
# ══════════════════════════════════════════════════════════════════

LEVERAGED_ETFS = [
    # 3x Leveraged ETFs (high volatility)
    "TQQQ", "SQQQ",    # NASDAQ 3x
    "UPRO", "SPXU",    # S&P 500 3x
    "TNA", "TZA",      # Russell 2000 3x
    "LABU", "LABD",    # Biotech 3x
    "DPST", "DRV",     # Real Estate 3x
    "NAIL",             # Homebuilders 3x
    "DFEN",             # Aerospace/Defense 3x
    "WANT",             # Consumer Discretionary 3x
    "WEBL", "WEBS",    # Internet 3x
    "TECL", "TECS",    # Technology 3x
    "FAS", "FAZ",      # Financial 3x
    "ERX", "ERY",      # Energy 3x
    "NUGT", "DUST",    # Gold Miners 3x
    "JNUG", "JDST",    # Junior Gold Miners 3x
    "SOXL", "SOXS",    # Semiconductor 3x
    # 2x Leveraged
    "SSO", "SDS",      # S&P 500 2x
    "QLD", "QID",      # NASDAQ 2x
    "UWM", "TWM",      # Russell 2000 2x
    "UCO", "SCO",      # Crude Oil 2x
    "AGQ", "ZSL",      # Silver 2x
    # Volatility products
    "UVXY", "SVXY",    # VIX-linked
    "VXX",             # VIX short-term
]

# Small/mid-cap high-vol frequent flyers
HIGH_VOL_SMALLCAPS = [
    "MARA", "RIOT", "COIN", "HOOD",  # Crypto-adjacent
    "GME", "AMC", "BBBY",             # Meme/retail favorites
    "PLUG", "FCEL", "BLNK",           # Clean energy volatile
    "PLTR", "SOFI", "LCID",           # Tech/EV mid-caps
    "RIVN", "NIO", "XPEV",            # EV small/mid
    "SNAP", "PINS",                    # Social media mid-caps
    "SPCE", "ASTR",                    # Space
    "DNA", "CRSP",                     # Genomics
    "IONQ", "RGTI",                    # Quantum computing
    "SMCI", "NVDL",                    # AI-adjacent leveraged
]


def alpaca_headers():
    return {
        "APCA-API-KEY-ID": ALPACA_API_KEY,
        "APCA-API-SECRET-KEY": ALPACA_SECRET_KEY,
    }


def get_option_premium_sample(symbol: str, days_ahead: int = 7) -> dict | None:
    """Get a sample of option premiums for a symbol to check if they're in our range."""
    exp_date = (date.today() + timedelta(days=days_ahead)).isoformat()
    url = f"{MARKET_DATA_BASE_URL}/v1beta1/options/snapshots/{symbol}"
    params = {
        "feed": ALPACA_DATA_FEED,
        "limit": 20,
        "expiration_date_lte": exp_date,
    }

    try:
        resp = requests.get(url, headers=alpaca_headers(), params=params, timeout=10)
        if resp.status_code != 200:
            return None
        snapshots = resp.json().get("snapshots", {})
        if not snapshots:
            return None

        premiums = []
        oi_total = 0
        for sym, snap in snapshots.items():
            quote = snap.get("latestQuote", {})
            bid = quote.get("bp", 0)
            ask = quote.get("ap", 0)
            if bid > 0 and ask > 0:
                mid = (bid + ask) / 2
                premiums.append(mid)
            oi = snap.get("openInterest", 0) or 0
            oi_total += oi

        if not premiums:
            return None

        return {
            "contract_count": len(premiums),
            "avg_premium": sum(premiums) / len(premiums),
            "min_premium": min(premiums),
            "max_premium": max(premiums),
            "total_oi": oi_total,
        }
    except Exception:
        return None


def scan_universe(
    max_market_cap: float = 10_000_000_000,  # $10B cap
    max_underlying_price: float = 100.0,
    min_volatility: float = 0.40,            # 40% annualized vol minimum
    min_premium: float = 0.10,               # Min $0.10 option premium
    max_premium: float = 5.00,               # Max $5.00 option premium
    min_oi: int = 50,                         # Min 50 O/I
    lookback_days: int = 20,
    skip_alpaca_check: bool = False,
) -> list[dict[str, Any]]:
    """
    Scan the leveraged ETF + high-vol smallcap universe for candidates.
    """
    all_symbols = list(set(LEVERAGED_ETFS + HIGH_VOL_SMALLCAPS))
    print(f"[SCANNER] Scanning {len(all_symbols)} symbols for pivot strategy candidates...")

    # Batch download price history
    try:
        data = yf.download(
            " ".join(all_symbols),
            period="3mo",
            interval="1d",
            auto_adjust=False,
            progress=False,
            threads=True,
        )
        if isinstance(data.columns, pd.MultiIndex):
            closes = data["Close"]
            volumes = data["Volume"]
        else:
            closes = pd.DataFrame({all_symbols[0]: data["Close"]})
            volumes = pd.DataFrame({all_symbols[0]: data["Volume"]})
    except Exception as e:
        print(f"[SCANNER] Failed to download price data: {e}")
        return []

    candidates = []
    for symbol in all_symbols:
        if symbol not in closes.columns:
            continue

        price_series = pd.to_numeric(closes[symbol], errors="coerce").dropna()
        if len(price_series) < lookback_days:
            continue

        last_price = float(price_series.iloc[-1])

        # Price filter
        if last_price > max_underlying_price or last_price <= 0.5:
            continue

        # Volatility calculation
        returns = price_series.pct_change().dropna().tail(lookback_days)
        if len(returns) < 5:
            continue
        ann_vol = float(returns.std() * (252 ** 0.5))
        if ann_vol < min_volatility:
            continue

        # Volume analysis
        vol_series = pd.to_numeric(volumes[symbol], errors="coerce").dropna()
        if vol_series.empty:
            continue
        avg_volume = float(vol_series.tail(20).mean())
        last_volume = float(vol_series.iloc[-1])
        rel_volume = last_volume / avg_volume if avg_volume > 0 else 0

        # Market cap estimate (rough, from yfinance)
        try:
            info = yf.Ticker(symbol).fast_info
            market_cap = getattr(info, "market_cap", 0) or 0
        except Exception:
            market_cap = 0

        # For ETFs, market_cap might return 0 — that's OK, include them
        if market_cap > max_market_cap and market_cap > 0:
            continue

        is_leveraged = symbol in LEVERAGED_ETFS
        is_3x = symbol in [
            "TQQQ", "SQQQ", "UPRO", "SPXU", "TNA", "TZA",
            "LABU", "LABD", "SOXL", "SOXS", "TECL", "TECS",
            "FAS", "FAZ", "ERX", "ERY", "NUGT", "DUST",
            "JNUG", "JDST", "DPST", "DRV", "NAIL", "DFEN",
            "WEBL", "WEBS",
        ]

        candidate = {
            "symbol": symbol,
            "last_price": round(last_price, 2),
            "annualized_vol": round(ann_vol, 4),
            "relative_volume": round(rel_volume, 2),
            "avg_daily_volume": int(avg_volume),
            "market_cap": market_cap,
            "is_leveraged_etf": is_leveraged,
            "leverage": "3x" if is_3x else ("2x" if is_leveraged else "1x"),
            "option_premiums": None,
            "viable": True,
            "rejection_reason": None,
        }

        # Check option premiums via Alpaca (optional, can be slow)
        if not skip_alpaca_check and ALPACA_API_KEY:
            premium_info = get_option_premium_sample(symbol)
            if premium_info:
                candidate["option_premiums"] = premium_info
                avg_prem = premium_info["avg_premium"]
                total_oi = premium_info["total_oi"]

                if avg_prem < min_premium:
                    candidate["viable"] = False
                    candidate["rejection_reason"] = f"Premium too low: ${avg_prem:.2f}"
                elif avg_prem > max_premium:
                    candidate["viable"] = False
                    candidate["rejection_reason"] = f"Premium too high: ${avg_prem:.2f}"
                elif total_oi < min_oi:
                    candidate["viable"] = False
                    candidate["rejection_reason"] = f"O/I too low: {total_oi}"
            else:
                candidate["viable"] = False
                candidate["rejection_reason"] = "No option chain available"

        candidates.append(candidate)

    # Sort by volatility (most volatile first)
    candidates.sort(key=lambda c: c["annualized_vol"], reverse=True)

    viable = [c for c in candidates if c["viable"]]
    rejected = [c for c in candidates if not c["viable"]]

    print(f"[SCANNER] Found {len(viable)} viable candidates, {len(rejected)} rejected")

    return candidates


def print_scan_results(candidates: list[dict], show_rejected: bool = False):
    """Pretty-print scan results."""
    viable = [c for c in candidates if c["viable"]]
    rejected = [c for c in candidates if not c["viable"]]

    print(f"\n{'=' * 90}")
    print(f"  PREMARKET SCANNER: {len(viable)} Viable Pivot Strategy Candidates")
    print(f"{'=' * 90}")
    print(
        f"  {'Symbol':<8} {'Price':>8} {'Vol%':>8} {'RV':>6} {'Lev':>4} "
        f"{'Avg Prem':>10} {'O/I':>8} {'Avg Vol':>12}"
    )
    print(f"  {'-' * 8} {'-' * 8} {'-' * 8} {'-' * 6} {'-' * 4} {'-' * 10} {'-' * 8} {'-' * 12}")

    for c in viable:
        prem = c.get("option_premiums") or {}
        avg_prem = f"${prem.get('avg_premium', 0):.2f}" if prem else "N/A"
        oi = str(prem.get("total_oi", 0)) if prem else "N/A"

        print(
            f"  {c['symbol']:<8} ${c['last_price']:>6.2f} "
            f"{c['annualized_vol'] * 100:>7.1f}% "
            f"{c['relative_volume']:>5.1f}x "
            f"{c['leverage']:>4} "
            f"{avg_prem:>10} "
            f"{oi:>8} "
            f"{c['avg_daily_volume']:>12,}"
        )

    if show_rejected and rejected:
        print(f"\n  Rejected ({len(rejected)}):")
        for c in rejected[:15]:
            print(f"    {c['symbol']:<8} - {c.get('rejection_reason', '?')}")

    print(f"{'=' * 90}")

    # Summary stats
    if viable:
        avg_vol = sum(c["annualized_vol"] for c in viable) / len(viable)
        avg_price = sum(c["last_price"] for c in viable) / len(viable)
        lev_count = sum(1 for c in viable if c["is_leveraged_etf"])
        print(f"\n  Avg Volatility: {avg_vol * 100:.1f}%  |  Avg Price: ${avg_price:.2f}  |  Leveraged: {lev_count}/{len(viable)}")


def save_candidates_for_brain(candidates: list[dict], output_path: Path = None):
    """Save viable candidates as JSON for the Athena brain to consume."""
    viable = [c for c in candidates if c["viable"]]
    output_path = output_path or Path(__file__).resolve().parent / "premarket_candidates.json"

    payload = {
        "scan_time": str(date.today()),
        "candidate_count": len(viable),
        "candidates": [
            {
                "symbol": c["symbol"],
                "last_price": c["last_price"],
                "annualized_vol": c["annualized_vol"],
                "leverage": c["leverage"],
                "is_leveraged_etf": c["is_leveraged_etf"],
                "avg_premium": (c.get("option_premiums") or {}).get("avg_premium"),
                "total_oi": (c.get("option_premiums") or {}).get("total_oi"),
            }
            for c in viable
        ],
    }

    output_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"\n[SCANNER] Saved {len(viable)} candidates to {output_path}")
    return payload


def main():
    parser = argparse.ArgumentParser(description="Athena Premarket Volatility Scanner")
    parser.add_argument("--max-cap", type=float, default=10e9,
                        help="Max market cap in dollars (default: $10B)")
    parser.add_argument("--max-price", type=float, default=100.0,
                        help="Max underlying price (default: $100)")
    parser.add_argument("--min-vol", type=float, default=0.40,
                        help="Min annualized volatility as decimal (default: 0.40 = 40%%)")
    parser.add_argument("--min-premium", type=float, default=0.10,
                        help="Min option premium (default: $0.10)")
    parser.add_argument("--max-premium", type=float, default=5.00,
                        help="Max option premium (default: $5.00)")
    parser.add_argument("--skip-options", action="store_true",
                        help="Skip Alpaca option premium checks (faster)")
    parser.add_argument("--show-rejected", action="store_true",
                        help="Show rejected candidates")
    parser.add_argument("--json", action="store_true",
                        help="Output JSON instead of table")
    parser.add_argument("--save", action="store_true",
                        help="Save results for brain consumption")

    args = parser.parse_args()

    candidates = scan_universe(
        max_market_cap=args.max_cap,
        max_underlying_price=args.max_price,
        min_volatility=args.min_vol,
        min_premium=args.min_premium,
        max_premium=args.max_premium,
        skip_alpaca_check=args.skip_options,
    )

    if args.json:
        viable = [c for c in candidates if c["viable"]]
        print(json.dumps(viable, indent=2, default=str))
    else:
        print_scan_results(candidates, show_rejected=args.show_rejected)

    if args.save:
        save_candidates_for_brain(candidates)


if __name__ == "__main__":
    main()
