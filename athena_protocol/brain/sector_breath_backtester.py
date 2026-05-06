"""
ATHENA Sector Breath Backtester v1
---------------------------------
Validates the new Sector Breath Scalping logic using historical IBKR data.

Features:
  1. Multi-ETF Universe Replay: Simulates scanning 35+ ETFs in parallel.
  2. Frozen Focus Simulation: Replicates the 3-minute focus lock.
  3. RVOL + Breath Proxy: Uses volume spikes and CLV (shadow analysis) as L2 proxies.
  4. Multi-Confirmation Gate: Direction, RVOL, Trade Density (Volume), and Imbalance (CLV).

Usage:
  python sector_breath_backtester.py --lookback "1 M" --universe "COMPLIANT"
"""

import asyncio

# Fix Python 3.14 event loop issue with ib_insync
_loop = asyncio.new_event_loop()
asyncio.set_event_loop(_loop)

# Fix Python 3.14 wait_for issue
_orig_wait_for = asyncio.wait_for

async def _safe_wait_for(fut, timeout):
    try:
        return await _orig_wait_for(fut, timeout)
    except RuntimeError as e:
        if "Timeout should be used inside a task" in str(e):
            return await fut
        raise

asyncio.wait_for = _safe_wait_for

import os
import json
import time
from datetime import datetime, timedelta
from collections import defaultdict, deque
from pathlib import Path
import pytz
from dotenv import load_dotenv
from ib_insync import IB, Stock, util
import numpy as np

# ── Configuration ───────────────────────────────────────────────
# Load .env from project root relative to this script
SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent.parent
load_dotenv(ROOT_DIR / ".env")

IB_HOST      = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT      = int(os.getenv("IB_PORT", "4002")) 
IB_CLIENT_ID = 116 

# Match SectorBreathTrader live settings
FOCUS_UPDATE_SEC        = 180     # 3 minutes focus lock
SCAN_INTERVAL_SEC       = 60      # 1 minute execution resolution for backtest
TOP_N_TO_TRADE          = 5
MIN_CONFIRMATIONS       = 3
MIN_RVOL_FOR_ENTRY      = 1.8
EST = pytz.timezone("US/Eastern")

# The compliant ETF universe
ALL_ETFS = [
    "SPY","QQQ","DIA","IWM",
    "XLK","XLV","XLF","XLY","XLP","XLI","XLU","XLE","XLB","XLRE",
    "SMH","XBI","IBB","KRE","KBE","XRT","XHB","XME","XOP","ITA","XLI",
    "VNQ","GLD","SLV","TLT","HYG","LQD","EEM","EFA","VT"
]

# ── Data Processing ──────────────────────────────────────────────

def get_clv_proxy(bar) -> float:
    """Closing Location Value: Proxy for L2 Imbalance (-1.0 to +1.0)."""
    tr = bar.high - bar.low
    if tr == 0: return 0.0
    return ((bar.close - bar.low) - (bar.high - bar.close)) / tr

def bar_time_est(bar) -> datetime:
    dt = bar.date
    if isinstance(dt, datetime):
        if dt.tzinfo is None: dt = pytz.utc.localize(dt)
        return dt.astimezone(EST)
    return datetime(dt.year, dt.month, dt.day, tzinfo=EST)

# ── Backtest Engine ─────────────────────────────────────────────

class SectorBreathBacktester:
    def __init__(self, lookback="1 M"):
        self.ib = IB()
        self.lookback = lookback
        self.raw_data = {} # ticker -> list of 1m bars
        self.results = []
        self.total_signals = 0
        self.passed_signals = 0

    async def fetch_data(self):
        print(f"[DATA] Connecting to IBKR for {self.lookback} of 1m bars...")
        await self.ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID)
        
        for sym in ALL_ETFS:
            try:
                contract = Stock(sym, "SMART", "USD")
                await self.ib.qualifyContractsAsync(contract)
                bars = await self.ib.reqHistoricalDataAsync(
                    contract,
                    endDateTime="",
                    durationStr=self.lookback,
                    barSizeSetting="1 min",
                    whatToShow="TRADES",
                    useRTH=True
                )
                if bars:
                    self.raw_data[sym] = bars
                    print(f"  {sym:6}: {len(bars):>5} bars")
            except Exception as e:
                print(f"  {sym:6}: FAILED - {e}")
            await asyncio.sleep(0.05)
        
        self.ib.disconnect()
        print(f"[DATA] Loaded {len(self.raw_data)} ETFs.")

    def run_simulation(self, optimize=False):
        print("\n[SIM] Starting multi-ticker simulation...")
        
        # Group all bars by timestamp
        time_map = defaultdict(dict)
        all_times = set()
        for sym, bars in self.raw_data.items():
            for b in bars:
                ts = bar_time_est(b)
                time_map[ts][sym] = b
                all_times.add(ts)
        
        sorted_times = sorted(list(all_times))
        
        if optimize:
            # Grid Search Parameters
            rvol_range = [1.5, 2.0, 2.5, 3.0]
            imb_range = [0.4, 0.5, 0.6, 0.7]
            conf_range = [3, 4]
            
            best_score = -1
            best_params = {}
            
            print(f"Optimizing over {len(rvol_range)*len(imb_range)*len(conf_range)} combinations...")
            
            for r_min in rvol_range:
                for i_min in imb_range:
                    for c_min in conf_range:
                        res = self._run_core_logic(sorted_times, time_map, r_min, i_min, c_min)
                        precision = res['precision']
                        signals_per_day = res['signals'] / max(1, len(self.raw_data[ALL_ETFS[0]]) / 390)
                        
                        # We want high precision AND manageable signal count (e.g. 5-50 per day)
                        score = precision if 5 <= signals_per_day <= 100 else 0
                        
                        if score > best_score:
                            best_score = score
                            best_params = {"RVOL": r_min, "IMB": i_min, "CONF": c_min, "PREC": precision, "SPD": signals_per_day}
                            print(f"  Best: RVOL={r_min}, IMB={i_min}, CONF={c_min} -> Prec: {precision:.1f}%, Signals/Day: {signals_per_day:.1f}")
            
            print("\n" + "="*66)
            print("  OPTIMIZATION COMPLETE")
            print("="*66)
            print(f"  Best Parameters: {best_params}")
            print("="*66)
        else:
            daily_stats = self._run_core_logic(sorted_times, time_map, MIN_RVOL_FOR_ENTRY, 0.15, MIN_CONFIRMATIONS, return_stats=True)
            self.print_results(daily_stats)

    def _run_core_logic(self, sorted_times, time_map, r_min, i_min, c_min, return_stats=False):
        # State tracking
        frozen_focus = []
        last_focus_update = datetime.min.replace(tzinfo=EST)
        rvol_windows = defaultdict(lambda: deque(maxlen=20))
        
        passed_signals = 0
        quality_list = []
        daily_stats = defaultdict(lambda: {"signals": 0, "quality": []})

        for i, ts in enumerate(sorted_times):
            for sym, bar in time_map[ts].items():
                rvol_windows[sym].append(bar.volume)

            if (ts - last_focus_update).total_seconds() >= FOCUS_UPDATE_SEC:
                scores = []
                for sym in ALL_ETFS:
                    if sym not in time_map[ts]: continue
                    bar = time_map[ts][sym]
                    prev_ts = sorted_times[i-1] if i > 0 else None
                    prev_bar = time_map[prev_ts].get(sym) if prev_ts else None
                    if not prev_bar: continue
                    
                    move = abs(bar.close - prev_bar.close) / prev_bar.close
                    vol = rvol_windows[sym]
                    avg_v = sum(vol) / len(vol) if vol else 1
                    rvol = bar.volume / avg_v if avg_v > 0 else 1
                    scores.append((sym, move * rvol))
                
                scores.sort(key=lambda x: x[1], reverse=True)
                frozen_focus = [s for s, _ in scores[:TOP_N_TO_TRADE]]
                last_focus_update = ts

            for sym in frozen_focus:
                if sym not in time_map[ts]: continue
                bar = time_map[ts][sym]
                prev_ts = sorted_times[i-1] if i > 0 else None
                prev_bar = time_map[prev_ts].get(sym) if prev_ts else None
                if not prev_bar: continue
                
                side = "CALL" if bar.close > prev_bar.close else "PUT"
                v_win = rvol_windows[sym]
                avg_v = sum(v_win) / len(v_win) if v_win else 1
                rvol = bar.volume / avg_v if avg_v > 0 else 1
                clv = get_clv_proxy(bar)
                
                c1 = (side == "CALL" and bar.close > prev_bar.close) or (side == "PUT" and bar.close < prev_bar.close)
                c2 = rvol >= r_min
                c3 = bar.volume > 5000 
                c4 = (side == "CALL" and clv > i_min) or (side == "PUT" and clv < -i_min)
                
                if sum([c1, c2, c3, c4]) >= c_min:
                    passed_signals += 1
                    future_idx = i + 5
                    if future_idx < len(sorted_times):
                        future_ts = sorted_times[future_idx]
                        future_bar = time_map[future_ts].get(sym)
                        if future_bar:
                            pnl = (future_bar.close - bar.close) / bar.close if side == "CALL" else (bar.close - future_bar.close) / bar.close
                            quality = 1 if pnl > 0.001 else 0
                            quality_list.append(quality)
                            if return_stats:
                                daily_stats[ts.date()]["quality"].append(quality)
                                daily_stats[ts.date()]["signals"] += 1
        
        if return_stats: return daily_stats
        
        precision = sum(quality_list) / len(quality_list) * 100 if quality_list else 0
        return {"precision": precision, "signals": passed_signals}

    def print_results(self, stats):
        print("\n" + "="*66)
        print("  ATHENA SECTOR BREATH BACKTEST RESULTS")
        print("="*66)
        print(f"  {'Date':<12} {'Signals':>8} {'Precision':>12}")
        
        total_prec = []
        for d in sorted(stats.keys()):
            s = stats[d]
            prec = sum(s["quality"]) / len(s["quality"]) * 100 if s["quality"] else 0
            print(f"  {str(d):<12} {s['signals']:>8} {prec:>11.1f}%")
            if s["quality"]: total_prec.extend(s["quality"])
        
        avg_prec = sum(total_prec) / len(total_prec) * 100 if total_prec else 0
        print("-" * 66)
        print(f"  AVERAGE PRECISION : {avg_prec:.1f}%")
        print("=" * 66)

async def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--lookback", type=str, default="1 M")
    parser.add_argument("--optimize", action="store_true")
    args = parser.parse_args()

    tester = SectorBreathBacktester(lookback=args.lookback)
    await tester.fetch_data()
    tester.run_simulation(optimize=args.optimize)

if __name__ == "__main__":
    util.patchAsyncio()
    asyncio.run(main())
