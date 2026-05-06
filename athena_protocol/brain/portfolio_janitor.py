"""
Athena Portfolio Janitor (The Porta Potty)
─────────────────────────────────────────────────────────
Loops through the active IBKR portfolio, evaluates existing positions ("bags"),
and ranks them into 3 categories:
- FLUSH: Dead capital, deep underwater, or expiring worthless. Need that buying power back.
- HOLD:  In the noise band, let it ride.
- DIG:   Winning positions showing strength, worth keeping or scaling.

Outputs state to `porta_potty.json` so the React War Room can display it.
Client ID: 130
"""

import asyncio
import json
import os
import time
from collections import defaultdict
from dataclasses import dataclass, asdict
from datetime import date, datetime
from typing import List, Dict

import pytz
from dotenv import load_dotenv
from ib_insync import IB, Contract, PortfolioItem, util, Stock, Option

util.patchAsyncio()

_orig_wait_for = asyncio.wait_for

async def _safe_wait_for(fut, timeout):
    try:
        return await _orig_wait_for(fut, timeout)
    except RuntimeError as e:
        if "Timeout should be used inside a task" in str(e):
            return await fut
        raise

asyncio.wait_for = _safe_wait_for
load_dotenv()

# ── Config ────────────────────────────────────────────────────────────────────
IB_HOST = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT = int(os.getenv("IB_PORT", "4002"))
IB_CLIENT_ID = 130

JSON_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "porta_potty.json")

EST = pytz.timezone("US/Eastern")

@dataclass
class BagScore:
    symbol: str
    sec_type: str
    position: float
    market_price: float
    average_cost: float
    market_value: float
    unrealized_pnl: float
    return_pct: float
    action: str      # 'FLUSH', 'HOLD', 'DIG'
    thesis: str      # Reasoning
    dte: int = -1    # Days to expiry (for options)
    delta: float = 0.0

class PortfolioJanitor:
    def __init__(self):
        self.ib = IB()
        self.bags: List[BagScore] = []

    async def connect(self):
        print(f"[JANITOR] Connecting to IBKR {IB_HOST}:{IB_PORT} (Client {IB_CLIENT_ID})...")
        await self.ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID, timeout=0)
        self.ib.reqMarketDataType(1)  # 1 = Live, 3 = Delayed if no subs
        print("[JANITOR] Connected. Grabbing the plunger...")

    async def evaluate_portfolio(self):
        """Fetch and evaluate all open positions."""
        print("[JANITOR] Inspecting the Porta Potty...")
        
        # Pull fresh portfolio data
        items = self.ib.portfolio()
        if not items:
            print("[JANITOR] Portfolio is completely empty. Buying power is maxed!")
            self.bags = []
            return

        print(f"[JANITOR] Found {len(items)} active positions. Evaluating...")
        
        scored_bags = []
        today = date.today()

        for item in items:
            contract = item.contract
            pos = item.position
            if pos == 0:
                continue

            avg_cost = item.averageCost
            mkt_price = item.marketPrice
            mkt_value = item.marketValue
            pnl = item.unrealizedPNL
            
            # Prevent division by zero
            cost_basis = avg_cost * abs(pos)
            if contract.secType == 'OPT':
                cost_basis *= float(contract.multiplier or 100)
                
            return_pct = (pnl / cost_basis * 100) if cost_basis > 0 else 0.0

            action = "HOLD"
            thesis = "Routine bag. In the noise band."
            dte = -1
            delta = 0.0

            # ── FLUSH / DIG LOGIC ───────────────────────────────────────
            
            if contract.secType == "OPT":
                # Option Logic
                exp_str = contract.lastTradeDateOrContractMonth
                if exp_str and len(exp_str) == 8:
                    exp_date = date(int(exp_str[:4]), int(exp_str[4:6]), int(exp_str[6:8]))
                    dte = (exp_date - today).days
                
                # We need rough Greeks if we can get them.
                # For now, base it on DTE and deep red %
                if dte == 0 and return_pct < -50:
                    action = "FLUSH"
                    thesis = "0DTE bleeding out. Flush it before it expires 100% worthless."
                elif dte >= 0 and dte <= 2 and return_pct < -60:
                    action = "FLUSH"
                    thesis = "Short expiry and deeply underwater. Theta is killing it."
                elif return_pct > 50:
                    action = "DIG"
                    thesis = "+50% printed! Good entry, trail a stop."
                elif return_pct < -80:
                    action = "FLUSH"
                    thesis = "-80% zombie bag. Dead capital. Flush for buying power."
                    
            else:
                # Equity / Stock Logic
                if return_pct < -15.0:
                    action = "FLUSH"
                    thesis = f"Underwater {-return_pct:.1f}%. Capital is trapped. Flush it."
                elif return_pct > 10.0:
                    action = "DIG"
                    thesis = "Trending up. Keep letting it run."
                elif mkt_value < 100: # Dust position
                    action = "FLUSH"
                    thesis = "Dust position under $100. Cleaning house."

            bag = BagScore(
                symbol=contract.symbol,
                sec_type=contract.secType,
                position=pos,
                market_price=mkt_price,
                average_cost=avg_cost,
                market_value=mkt_value,
                unrealized_pnl=pnl,
                return_pct=return_pct,
                action=action,
                thesis=thesis,
                dte=dte,
                delta=delta
            )
            scored_bags.append(bag)

        self.bags = sorted(scored_bags, key=lambda x: x.return_pct)
        
        # Write to JSON
        state = {
            "timestamp": time.time(),
            "total_bags": len(self.bags),
            "total_flush_value": sum(b.market_value for b in self.bags if b.action == "FLUSH"),
            "items": [asdict(b) for b in self.bags]
        }
        
        with open(JSON_PATH, "w") as f:
            json.dump(state, f, indent=2)

        flush_count = len([b for b in self.bags if b.action == 'FLUSH'])
        print(f"[JANITOR] Evaluation complete. Found {flush_count} items to FLUSH.")

    async def run(self):
        print("="*60)
        print("🧻 ATHENA PORTA POTTY (PORTFOLIO JANITOR) INITIALIZING...")
        print("="*60)
        
        try:
            await self.connect()
            while True:
                await self.evaluate_portfolio()
                # Run every 60 seconds
                await asyncio.sleep(60)
                
        except ConnectionRefusedError:
            print("[JANITOR] ERROR: Could not connect to IB Gateway on port 4002.")
        except Exception as e:
            print(f"[JANITOR] EXCEPTION: {e}")
        finally:
            if self.ib.isConnected():
                self.ib.disconnect()

if __name__ == "__main__":
    _loop = asyncio.new_event_loop()
    asyncio.set_event_loop(_loop)
    try:
        _loop.run_until_complete(PortfolioJanitor().run())
    except KeyboardInterrupt:
        print("[JANITOR] Shutting down.")
