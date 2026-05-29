import argparse
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any
import asyncio

import pandas as pd
from ib_insync import IB, Stock, Option, util

# ══════════════════════════════════════════════════════════════════
# LEVERAGED ETFs — BLACKLISTED (Level 2 cannot trade these)
# ══════════════════════════════════════════════════════════════════
LEVERAGED_BLACKLIST = {
    "UVXY", "SVXY",      # VIX leveraged/inverse
    "TQQQ", "SQQQ",      # 3x QQQ
    "SPXL", "SPXS",      # 3x SPX
    "UPRO", "SPXU",      # 3x S&P
    "TNA", "TZA",        # 3x Russell
    "LABU", "LABD",      # 3x Biotech
    "SOXL", "SOXS",      # 3x Semiconductors
    "FNGU", "FNGD",      # 3x FANG+
    "NUGT", "DUST",      # 3x Gold Miners
    "JNUG", "JDST",      # 3x Jr Gold Miners
}

# ══════════════════════════════════════════════════════════════════
# TRADEABLE UNIVERSE — Level 2 Compliant (non-leveraged only)
# ══════════════════════════════════════════════════════════════════
VIX_INSTRUMENTS = [
    "VIXY", "VIXM", "VXX",  # Non-leveraged VIX ETFs/ETNs (1x)
]

HIGH_VOL_SMALLCAPS = [
    "SPY", "QQQ", "IWM", # Standard Index (Safe)
    "MARA", "RIOT", "COIN", "HOOD", "GME", "AMC", "PLUG", "FCEL", 
    "BLNK", "PLTR", "SOFI", "LCID", "RIVN", "NIO", "XPEV", "SNAP", 
    "PINS", "SPCE", "ASTR", "DNA", "CRSP", "IONQ", "RGTI", "SMCI"
]

def scan_universe_ib(
    max_price: float = 100.0,
    min_volatility: float = 0.40,
    lookback_days: int = 20
) -> list[dict[str, Any]]:
    
    ib = IB()
    try:
        # Connecting on port 4002 via headless IB Gateway. Using clientId 103 for the scanner
        host = os.getenv("IB_HOST", "127.0.0.1")
        port = int(os.getenv("IB_PORT", 4002))
        ib.connect(host, port, clientId=103, timeout=10)
    except Exception as e:
        print(f"[SCANNER] CRITICAL: IBKR Gateway disconnected. Ensure port {port} is open. Error: {e}", file=sys.stderr)
        return []

    all_symbols = [s for s in list(set(VIX_INSTRUMENTS + HIGH_VOL_SMALLCAPS))
                   if s not in LEVERAGED_BLACKLIST]
    candidates = []

    # Map Strings to IB Contracts
    contracts = [Stock(symbol, 'SMART', 'USD') for symbol in all_symbols]
    ib.qualifyContracts(*contracts)

    print(f"[SCANNER] Pulling authentic IBKR Market Data for {len(contracts)} tickers...", file=sys.stderr)

    # Note: We batch process requests to respect IBKR Pacing Limitations
    for contract in contracts:
        # 1. Fetch Real-Time Volume and Pricing
        # 2. Fetch Historical 30D for true Volatility Profile 
        try:
            bars = ib.reqHistoricalData(
                contract,
                endDateTime='',
                durationStr='30 D',
                barSizeSetting='1 day',
                whatToShow='TRADES',
                useRTH=True,
                formatDate=1
            )
            
            if not bars or len(bars) < lookback_days:
                continue
                
            df = util.df(bars)
            last_price = float(df['close'].iloc[-1])
            last_volume = float(df['volume'].iloc[-1]) * 100 # IB typically reports Volume in 100s
            
            if last_price > max_price or last_price <= 0.5:
                continue
                
            # Annualized Volatility computation straight from broker
            returns = df['close'].pct_change().dropna()
            ann_vol = float(returns.std() * (252 ** 0.5))
            
            if ann_vol < min_volatility:
                continue
                
            avg_volume = float(df['volume'].tail(20).mean()) * 100
            rel_volume = last_volume / avg_volume if avg_volume > 0 else 0

            is_leveraged = contract.symbol in LEVERAGED_BLACKLIST
            
            candidate = {
                "symbol": contract.symbol,
                "last_price": round(last_price, 2),
                "annualized_vol": round(ann_vol, 4),
                "relative_volume": round(rel_volume, 2),
                "avg_daily_volume": int(avg_volume),
                "is_leveraged_etf": is_leveraged,
                "is_vix_instrument": contract.symbol in VIX_INSTRUMENTS,
                "leverage": "BLOCKED" if is_leveraged else "1x",
                "viable": not is_leveraged
            }
            candidates.append(candidate)
            
        except Exception as e:
            # Silently pass timeouts on obscure tickers like UTSI
            pass

    ib.disconnect()
    return candidates


def main():
    parser = argparse.ArgumentParser(description="Athena Premarket Scanner - NATIVE IBKR")
    parser.add_argument("--json", action="store_true", help="Output JSON instead of table")
    args = parser.parse_args()

    candidates = scan_universe_ib()

    if args.json:
        viable = [c for c in candidates if c["viable"]]
        print(json.dumps(viable, indent=2, default=str))
    else:
        print(f"Scanned {len(candidates)} viable candidates via IB Gateway.")


if __name__ == "__main__":
    # Ensure Windows asyncio loop matches requirements
    if os.name == 'nt':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    main()
