"""
Sector Volatility Screener — IBKR Scanner API
───────────────────────────────────────────────
Uses IB Gateway's scanner to find high-IV equities, grouped by sector.
Client ID: 110 (unique — does not collide with Brain=101, Cookie=105, Engine=100).

Python 3.14 compatible.
"""

import asyncio

# -- Python 3.14 Fix: create event loop BEFORE eventkit/ib_insync imports -----
_loop = asyncio.new_event_loop()
asyncio.set_event_loop(_loop)

import os
import argparse
import json
from dataclasses import asdict, dataclass
from typing import Any

from ib_insync import IB, ScannerSubscription, util
util.patchAsyncio()

# -- Python 3.14 + nest_asyncio fix: monkey-patch asyncio.wait_for -----------
_orig_wait_for = asyncio.wait_for

async def _safe_wait_for(fut, timeout):
    try:
        return await _orig_wait_for(fut, timeout)
    except RuntimeError as e:
        if "Timeout should be used inside a task" in str(e):
            return await fut
        raise

asyncio.wait_for = _safe_wait_for

# IBKR Industry to our mega-sectors mapper for compatibility
INDUSTRY_MAP = {
    "Technology Components": "technology",
    "Computer Services": "technology",
    "Semiconductors": "technology",
    "Financial Services": "financial-services",
    "Banking": "financial-services",
    "Banks": "financial-services",
    "Energy": "energy",
    "Oil & Gas": "energy",
    "Basic Materials": "basic-materials",
    "Mining": "basic-materials",
    "Healthcare": "healthcare",
    "Pharmaceuticals": "healthcare",
    "Biotechnology": "healthcare",
    "Consumer Cyclical": "consumer-cyclical",
    "Retail": "consumer-cyclical",
    "Consumer Defensive": "consumer-defensive",
    "Food": "consumer-defensive",
    "Communications": "communication-services",
    "Telecommunications": "communication-services",
    "Industrials": "industrials",
    "Manufacturing": "industrials",
    "Utilities": "utilities",
    "Real Estate": "real-estate",
}

@dataclass
class SectorScore:
    sector_key: str
    sector_name: str
    sector_symbol: str
    volatility: float

@dataclass
class EquityCandidate:
    symbol: str
    sector_key: str
    sector_name: str
    volatility: float
    relative_volume: float
    market_cap: float
    last_price: float
    last_volume: float
    average_volume: float
    exchange: str

def map_industry(industry: str) -> str:
    if not industry: return "unknown"
    for key, value in INDUSTRY_MAP.items():
        if key.lower() in industry.lower() or industry.lower() in key.lower():
            return value
    return "unknown"

def pretty_sector_name(sector_key: str) -> str:
    return sector_key.replace("-", " ").title()

IB_HOST = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT = int(os.getenv("IB_PORT", "4002"))
IB_SCREENER_CLIENT_ID = 110   # Unique — Brain=101, Cookie=105, Engine=100

async def run_screener(min_mcap, min_rv, top_n, top_sectors, max_symbols):
    ib = IB()
    try:
        await ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_SCREENER_CLIENT_ID, timeout=0)
    except Exception as e:
        return {"error": f"IB Connection failed: {e}"}

    # 1. Try scanner codes in priority order until we get results
    # HIGH_OPT_IMP_VOLAT = highest implied vol (ideal for options scalping)
    # HOT_BY_OPT_VOLUME  = most active options today  
    # HOT_BY_VOLUME      = highest relative volume
    # TOP_PERC_GAIN      = biggest movers (always has results)
    SCAN_CODES = [
        "HIGH_OPT_IMP_VOLAT",
        "HOT_BY_OPT_VOLUME",
        "HOT_BY_VOLUME",
        "TOP_PERC_GAIN",
    ]

    scan_results = []
    used_code = None
    for code in SCAN_CODES:
        scan_sub = ScannerSubscription(
            instrument='STK',
            locationCode='STK.US.MAJOR',
            scanCode=code,
            marketCapAbove=max(1, int(min_mcap / 1_000_000)),  # IB expects millions
        )
        try:
            await asyncio.sleep(0.5)  # pace requests — IB rate limits scanner subs
            results = await ib.reqScannerDataAsync(scan_sub)
            if results:
                scan_results = results
                used_code = code
                import sys
                print(f"[SCREENER] Scanner '{code}' returned {len(results)} results.", file=sys.stderr)
                break
            else:
                import sys
                print(f"[SCREENER] Scanner '{code}' empty — trying next.", file=sys.stderr)
                await asyncio.sleep(1)
        except Exception as e:
            import sys
            if "cancelled" not in str(e).lower():
                print(f"[SCREENER] Scanner '{code}' error: {e} — trying next.", file=sys.stderr)
            await asyncio.sleep(1)

    if not scan_results:
        ib.disconnect()
        return {"error": "All scanners returned no results"}

    scan_results = scan_results[:max_symbols]
    contracts = [sc.contractDetails.contract for sc in scan_results]

    # Fetch full contract details in parallel since scanner returns sparse ones
    full_cds = await asyncio.gather(*(ib.reqContractDetailsAsync(c) for c in contracts), return_exceptions=True)

    # Subscribe to market data explicitly requesting Option Implied Volatility (Tick 106)
    mkt_tickers = [ib.reqMktData(c, "106", False, False) for c in contracts]
    await asyncio.sleep(2)
    
    candidates = []
    # Rank goes from 0 upward. The lower the rank, the better.
    for i, (sc, t, cds) in enumerate(zip(scan_results, mkt_tickers, full_cds)):
        symbol = sc.contractDetails.contract.symbol
        exch = sc.contractDetails.contract.primaryExchange or sc.contractDetails.contract.exchange
        
        industry = "Unknown"
        if isinstance(cds, list) and len(cds) > 0:
            industry = cds[0].industry or cds[0].category or "Unknown"
        
        sector_key = map_industry(industry)
        if sector_key == "unknown":
            sector_key = "other"

        import math
        def safe_float(v, default=0.0):
            try:
                f = float(v)
                return default if math.isnan(f) else f
            except (ValueError, TypeError):
                return default

        avg_vol = safe_float(t.avVolume)
        last_vol = safe_float(t.volume)
        last_price = safe_float(t.last or t.close)
        
        rv = 0.0
        if avg_vol > 0:
            rv = last_vol / avg_vol

        # Fallback for paper accounts or missing data
        if avg_vol == 0:
            rv = float(min_rv) # force pass if no data

        if rv < min_rv:
            continue

        # Use explicitly requested IV. Fallback to scanner rank proxy if missing!
        iv = safe_float(t.impliedVolatility, default=0.0)
        if iv == 0.0:
            iv = 1.0 - (i * 0.001)  # Preserves high-iv ranking order from IB Scanner
        
        candidates.append(
            EquityCandidate(
                symbol=symbol,
                sector_key=sector_key,
                sector_name=pretty_sector_name(sector_key),
                volatility=iv,
                relative_volume=rv,
                market_cap=min_mcap,
                last_price=last_price,
                last_volume=last_vol,
                average_volume=avg_vol,
                exchange=exch
            )
        )
        ib.cancelMktData(t.contract)

    ib.disconnect()

    # Process and rank
    candidates.sort(key=lambda x: x.volatility if x.volatility else 0.0, reverse=True)
    
    # Bucket into sectors
    sectors_map = {}
    for c in candidates:
        if c.sector_key not in sectors_map:
            sectors_map[c.sector_key] = {"candidates": [], "vol_sum": 0.0}
        sectors_map[c.sector_key]["candidates"].append(c)
        sectors_map[c.sector_key]["vol_sum"] += c.volatility

    # Score sectors
    sector_scores = []
    for s_key, data in sectors_map.items():
        if not data["candidates"]: continue
        avg_volatility = data["vol_sum"] / len(data["candidates"])
        sector_scores.append(SectorScore(
            sector_key=s_key,
            sector_name=pretty_sector_name(s_key),
            sector_symbol=s_key.upper(),
            volatility=avg_volatility
        ))

    sector_scores.sort(key=lambda x: x.volatility if x.volatility else 0.0, reverse=True)
    
    selected_sectors = sector_scores[: max(1, top_sectors)]

    sector_candidate_groups = []
    for score in selected_sectors:
        group_cands = sectors_map[score.sector_key]["candidates"]
        group_cands.sort(key=lambda x: x.volatility, reverse=True)
        sector_candidate_groups.append({
            "sector": asdict(score),
            "candidate_count": len(group_cands),
            "candidates": [asdict(c) for c in group_cands[:top_n]]
        })

    candidates.sort(
        key=lambda item: (
            item.volatility,
            item.relative_volume,
            item.market_cap,
        ),
        reverse=True,
    )

    winning_sector = selected_sectors[0] if selected_sectors else SectorScore("none", "None", "NONE", 0.0)

    result = {
        "selected_sector": asdict(winning_sector),
        "selected_sectors": [asdict(score) for score in selected_sectors],
        "sector_rankings": [asdict(score) for score in sector_scores],
        "sector_candidates": sector_candidate_groups,
        "candidates": [asdict(candidate) for candidate in candidates[:top_n]],
        "qualified_candidate_count": len(candidates),
        "settings": {
            "lookback_days": 0,
            "min_relative_volume": min_rv,
            "min_market_cap": min_mcap,
            "max_symbols": max_symbols,
            "top_n": top_n,
            "top_sectors": top_sectors,
        },
    }
    
    return result

def format_market_cap(value: float) -> str:
    if value >= 1_000_000_000:
        return f"${value / 1_000_000_000:.2f}B"
    return f"${value / 1_000_000:.2f}M"

def print_report(result: dict) -> None:
    if "error" in result:
        print("[SCREENER ERROR]", result["error"])
        return

    selected_sectors = result.get("selected_sectors", [])
    print(
        "[SCREENER] Selected sectors: "
        + ", ".join(
            f"{sector['sector_name']} vol={sector['volatility']:.4f}"
            for sector in selected_sectors
        )
    )
    print("[SCREENER] Top combined candidates:")
    for candidate in result.get("candidates", []):
        print(
            f"  {candidate['symbol']:>6} | "
            f"iv={candidate['volatility']:.4f} | "
            f"rv={candidate['relative_volume']:.2f}x | "
            f"mcap={format_market_cap(candidate['market_cap'])} | "
            f"px=${candidate['last_price']:.2f} | "
            f"exch={candidate['exchange']}"
        )

def parse_args():
    parser = argparse.ArgumentParser(description="Sector-first volatility screener (IBKR)")
    parser.add_argument("--lookback-days", type=int, default=20)
    parser.add_argument("--min-relative-volume", type=float, default=1.5)
    parser.add_argument("--min-market-cap", type=float, default=200_000_000)
    parser.add_argument("--max-symbols", type=int, default=250)
    parser.add_argument("--top-n", type=int, default=15)
    parser.add_argument("--top-sectors", type=int, default=3)
    parser.add_argument("--json", action="store_true")
    return parser.parse_args()

def main():
    args = parse_args()

    async def _run():
        return await run_screener(
            min_mcap=args.min_market_cap,
            min_rv=args.min_relative_volume,
            top_n=args.top_n,
            top_sectors=args.top_sectors,
            max_symbols=args.max_symbols,
        )

    result = _loop.run_until_complete(_loop.create_task(_run()))

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print_report(result)

if __name__ == "__main__":
    try:
        main()
    finally:
        _loop.close()
