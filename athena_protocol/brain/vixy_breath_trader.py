"""
Athena Breath Trader — Trades VIXY and SOXS options using the Synthetic VIX Edge.

Level 2 Compliant: Buys/sells calls and puts on non-leveraged ETFs.
  - VIXY (ProShares VIX Short-Term Futures ETF)
  - SOXS (Direxion Daily Semiconductor Bear 3x)
"""

import asyncio
import json
import math
import os
import socket
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

_loop = asyncio.new_event_loop()
asyncio.set_event_loop(_loop)

from dotenv import load_dotenv
from ib_insync import IB, Stock, Option, Contract, util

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

# ── Config ────────────────────────────────────────────────────────────
IB_HOST      = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT      = int(os.getenv("IB_PORT", "4002"))
IB_CLIENT_ID = 126

# Target ETFs that move inversely to the market
# Note: SOXS removed because it is 3x leveraged and requires Leveraged ETF permissions.
TARGET_ETFS = ["VIXY"]

# UDP ports
UDP_LISTEN_PORT  = 5006
UDP_RUST_PORT    = 5007
UDP_IP           = os.getenv("ATHENA_UDP_IP", "127.0.0.1")

# Strategy params
SYNTH_VIX_DELTA_THRESHOLD  = 0.15
DIRECTION_WINDOW           = 8
MIN_DIRECTION_STREAK       = 3
OPTION_EXPIRY_DAYS_MIN     = 7
OPTION_EXPIRY_DAYS_MAX     = 45
STRIKE_OTM_PCT             = 0.03
MAX_OPTION_PRICE           = 5.00
MIN_OPTION_PRICE           = 0.10
MAX_CONCURRENT_POSITIONS   = 6   # allow up to 6 positions (3 per ETF)
EXIT_STOP_LOSS_PCT         = -0.25
EXIT_MAX_HOLD_MIN          = 60
EOD_FLATTEN_TIME           = "15:45"

import pytz
EST = pytz.timezone("US/Eastern")


# ── Data Structures ──────────────────────────────────────────────────

@dataclass
class SynthVixReading:
    timestamp: float
    synthetic: float
    real: float
    delta: float

@dataclass
class PositionInfo:
    symbol: str          # Full OPRA symbol
    ticker: str          # Underlying ETF
    side: str            # "call" or "put"
    entry_price: float
    qty: int
    entry_time: datetime
    contract: Optional[object] = None
    high_water: float = 0.0
    
    @property
    def cost_basis(self) -> float:
        return self.entry_price * 100 * self.qty


class DirectionState:
    def __init__(self, window: int = 8):
        self.readings: deque = deque(maxlen=window)
        self.direction: str = "flat"  # "rising", "falling", "flat"
        self.streak: int = 0
        self.momentum: float = 0.0
        self.prev_direction: str = "flat"
    
    def update(self, reading: SynthVixReading) -> bool:
        self.readings.append(reading)
        if len(self.readings) < 3:
            return False
        
        deltas = [r.delta for r in self.readings]
        weights = [(i + 1) / len(deltas) for i in range(len(deltas))]
        self.momentum = sum(d * w for d, w in zip(deltas, weights)) / sum(weights)
        
        old_dir = self.direction
        if self.momentum > SYNTH_VIX_DELTA_THRESHOLD:
            self.direction = "rising"
        elif self.momentum < -SYNTH_VIX_DELTA_THRESHOLD:
            self.direction = "falling"
        else:
            self.direction = "flat"
        
        if self.direction == old_dir:
            self.streak += 1
        else:
            self.prev_direction = old_dir
            self.streak = 1
        
        pivot = (old_dir != "flat" and self.direction != "flat" 
                 and old_dir != self.direction)
        return pivot


# ── Main Engine ──────────────────────────────────────────────────────

class BreathTrader:
    def __init__(self):
        self.ib = IB()
        self.direction = DirectionState(DIRECTION_WINDOW)
        self.positions: list[PositionInfo] = []
        self.etf_prices: dict = {t: 0.0 for t in TARGET_ETFS}
        self.option_quotes: dict = {}   # symbol -> {...}
        self.rust_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.signal_count = 0
        self.trade_count = 0
        self.total_pnl = 0.0
        self.last_signal_time = {t: 0.0 for t in TARGET_ETFS}
    
    async def connect(self):
        print(f"[BRAIN] Connecting to IBKR {IB_HOST}:{IB_PORT} (paper)...")
        await self.ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID, timeout=0)
        self.ib.reqMarketDataType(1)
        print("[BRAIN] Connected to IB Gateway.")
    
    async def setup_etfs(self):
        for ticker in TARGET_ETFS:
            stock = Stock(ticker, "SMART", "USD")
            qualified = await self.ib.qualifyContractsAsync(stock)
            if not qualified:
                print(f"[BRAIN] ERROR: Could not qualify {ticker}!")
                continue
            
            t = self.ib.reqMktData(stock, "", False, False)
            await asyncio.sleep(2.0)
            self.etf_prices[ticker] = float(t.last or t.close or 0)
            print(f"[BRAIN] {ticker} spot: ${self.etf_prices[ticker]:.2f}")
            
            if self.etf_prices[ticker] <= 0:
                print(f"[BRAIN] ERROR: No {ticker} price data!")
                continue
            
            chains = await self.ib.reqSecDefOptParamsAsync(ticker, "", "STK", qualified[0].conId)
            if not chains:
                print(f"[BRAIN] ERROR: No option chain for {ticker}!")
                continue
            
            chain = next((c for c in chains if c.exchange == "SMART"), chains[0])
            from datetime import date
            today = date.today()
            def exp_date(s):
                return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
            
            valid_exps = sorted([e for e in chain.expirations if OPTION_EXPIRY_DAYS_MIN <= (exp_date(e) - today).days <= OPTION_EXPIRY_DAYS_MAX])
            if not valid_exps:
                continue
            
            target_exp = valid_exps[0]
            all_strikes = sorted(chain.strikes)
            atm = min(all_strikes, key=lambda s: abs(s - self.etf_prices[ticker]))
            atm_idx = all_strikes.index(atm)
            wing = 5
            selected_strikes = all_strikes[max(0, atm_idx - wing):min(len(all_strikes), atm_idx + wing + 1)]
            
            for strike in selected_strikes:
                for right in ("C", "P"):
                    try:
                        opt = Option(ticker, target_exp, strike, right, "SMART")
                        q = await self.ib.qualifyContractsAsync(opt)
                        if q:
                            contract = q[0]
                            t_opt = self.ib.reqMktData(contract, "", False, False)
                            key = f"{ticker}{target_exp}{right}{strike:.0f}"
                            self.option_quotes[key] = {
                                "contract": contract,
                                "ticker_obj": t_opt,
                                "underlying": ticker,
                                "strike": strike,
                                "right": right,
                                "expiry": target_exp,
                                "bid": 0.0,
                                "ask": 0.0,
                            }
                    except Exception:
                        pass
                    await asyncio.sleep(0.1)
        print(f"[BRAIN] Subscribed to {len(self.option_quotes)} option contracts.")
    
    def refresh_quotes(self):
        for key, q in self.option_quotes.items():
            t = q["ticker_obj"]
            if t.bid and t.bid > 0: q["bid"] = float(t.bid)
            if t.ask and t.ask > 0: q["ask"] = float(t.ask)
    
    def select_option(self, ticker: str, side: str) -> Optional[dict]:
        right = "C" if side == "call" else "P"
        candidates = []
        for key, q in self.option_quotes.items():
            if q["underlying"] != ticker or q["right"] != right:
                continue
            bid, ask = q["bid"], q["ask"]
            if bid <= 0 or ask <= 0: continue
            mid = (bid + ask) / 2
            if mid < MIN_OPTION_PRICE or mid > MAX_OPTION_PRICE: continue
            spread_pct = (ask - bid) / bid if bid > 0 else 99
            if spread_pct > 0.30: continue
            
            otm_pct = abs(q["strike"] - self.etf_prices[ticker]) / self.etf_prices[ticker]
            candidates.append({**q, "mid": mid, "spread_pct": spread_pct, "otm_pct": otm_pct, "key": key})
            
        if not candidates: return None
        candidates.sort(key=lambda c: c["otm_pct"] + c["spread_pct"])
        for c in candidates:
            if c["otm_pct"] <= STRIKE_OTM_PCT * 2:
                return c
        return candidates[0]
    
    def send_signal_to_rust(self, action: str, opt: dict, side: str):
        bid = opt.get("bid", 0.0)
        ask = opt.get("ask", 0.0)
        spread_pct = (ask - bid) / bid if bid > 0 else 0.0
        
        # User requested bid - 0.03 entry advantage!
        limit_price = max(round(bid - 0.03, 2), 0.01)
        
        expiry = opt.get("expiry", "20260515")
        right = opt.get("right", "C")
        strike_int = int(opt.get("strike", 0) * 1000)
        ticker = opt.get("underlying", "VIXY")
        opra_symbol = f"{ticker}{expiry}{right}{strike_int:08d}"
        
        msg = f"{action},{opra_symbol},{limit_price:.2f},{spread_pct:.4f},{bid:.2f},{ask:.2f},0,0,{time.time():.3f},0.0"
        self.rust_sock.sendto(msg.encode(), (UDP_IP, UDP_RUST_PORT))
        print(f"  -> RUST STEALTH BIDDER: {msg}")
    
    async def place_paper_order(self, contract, limit_price: float) -> bool:
        from ib_insync import LimitOrder
        order = LimitOrder("BUY", 1, limit_price)
        order.tif = "IOC"
        trade = self.ib.placeOrder(contract, order)
        await asyncio.sleep(2.0)
        if trade.orderStatus.status in ("Filled", "Inactive"):
            fill_price = trade.orderStatus.avgFillPrice or limit_price
            print(f"  +FILLED: 1x @ ${fill_price:.2f}")
            return True
        self.ib.cancelOrder(order)
        print(f"  -NOT FILLED (IOC expired)")
        return False
    
    async def evaluate_signal(self, reading: SynthVixReading):
        self.direction.update(reading)
        self.refresh_quotes()
        
        # update spot prices
        for ticker in TARGET_ETFS:
            stk = Stock(ticker, "SMART", "USD")
            td = self.ib.reqTickers(stk)
            if td and (td[0].last or td[0].close):
                self.etf_prices[ticker] = float(td[0].last or td[0].close)
                
        await self.check_exits()
        
        now = datetime.now(EST)
        options_open = (now.hour > 9 or (now.hour == 9 and now.minute >= 30)) and now.hour < 16
        h, m = EOD_FLATTEN_TIME.split(":")
        if options_open and now.hour >= int(h) and now.minute >= int(m):
            await self.flatten_all("EOD")
            return
            
        if self.direction.streak < MIN_DIRECTION_STREAK: return
        if not options_open: return
        
        if len(self.positions) >= MAX_CONCURRENT_POSITIONS: return
        
        # Cooldown check
        now_ts = time.time()
        
        for ticker in TARGET_ETFS:
            if now_ts - self.last_signal_time[ticker] < 30.0:
                continue # wait 30s between entries per ticker
                
            # Count positions for this ticker
            ticker_pos = [p for p in self.positions if p.ticker == ticker]
            if len(ticker_pos) >= 3:
                continue # max 3 per ticker
                
            side = None
            if self.direction.direction == "rising": side = "call"
            elif self.direction.direction == "falling": side = "put"
            
            if side:
                opt = self.select_option(ticker, side)
                if opt:
                    await self.enter_position(opt, side)
                    self.last_signal_time[ticker] = now_ts
        self.write_warroom_state(reading)
    async def enter_position(self, opt: dict, side: str):
        contract = opt["contract"]
        # User requested entry advantage
        limit_price = max(round(opt["bid"] - 0.03, 2), 0.01)
        ticker = opt["underlying"]
        
        print(f"\n  ENTRY: {side.upper()} {ticker} ${opt['strike']:.0f} {opt['right']} @ ${limit_price:.2f}")
        self.send_signal_to_rust("BUY", opt, side)
        filled = await self.place_paper_order(contract, limit_price)
        
        if filled:
            pos = PositionInfo(
                symbol=f"{ticker}_{opt['expiry']}_{opt['right']}_{opt['strike']:.0f}",
                ticker=ticker,
                side=side,
                entry_price=limit_price,
                qty=1,
                entry_time=datetime.now(EST),
                contract=contract,
                high_water=limit_price,
            )
            self.positions.append(pos)
            self.trade_count += 1
            self.signal_count += 1
            
    async def check_exits(self):
        now = datetime.now(EST)
        to_close = []
        for i, pos in enumerate(self.positions):
            if not pos.contract: continue
            tickers = self.ib.reqTickers(pos.contract)
            if not tickers: continue
            current_bid = float(tickers[0].bid) if tickers[0].bid and tickers[0].bid > 0 else 0
            if current_bid <= 0: continue
            
            pos.high_water = max(pos.high_water, current_bid)
            pnl_pct = (current_bid - pos.entry_price) / pos.entry_price
            hold_min = (now - pos.entry_time).total_seconds() / 60
            
            exit_reason = None
            
            # Sliding scale profit target: 20% down 5% every 5 mins (bottom out at 5%)
            intervals = int(hold_min // 5)
            dynamic_target = max(0.05, 0.20 - (intervals * 0.05))
            
            if pnl_pct >= dynamic_target:
                exit_reason = f"PROFIT ({pnl_pct*100:.1f}% >= target {dynamic_target*100:.1f}%)"
            elif pnl_pct <= EXIT_STOP_LOSS_PCT:
                exit_reason = f"STOP LOSS ({pnl_pct*100:.1f}%)"
            elif hold_min >= EXIT_MAX_HOLD_MIN:
                exit_reason = f"MAX HOLD ({hold_min:.0f}min)"
            elif pos.high_water > pos.entry_price:
                trail_pct = (current_bid - pos.high_water) / pos.high_water
                if trail_pct <= -0.15:
                    exit_reason = f"TRAIL STOP (HW=${pos.high_water:.2f})"
                    
            if exit_reason:
                pnl = (current_bid - pos.entry_price) * 100 * pos.qty
                print(f"\n  EXIT {pos.symbol}: {exit_reason} P&L=${pnl:.2f}")
                from ib_insync import MarketOrder
                self.ib.placeOrder(pos.contract, MarketOrder("SELL", pos.qty))
                await asyncio.sleep(1.0)
                self.total_pnl += pnl
                exit_opt = {
                    "bid": current_bid, "ask": current_bid * 1.01,
                    "underlying": pos.ticker,
                    "expiry": pos.symbol.split("_")[1],
                    "right": pos.symbol.split("_")[2],
                    "strike": float(pos.symbol.split("_")[3]),
                }
                self.send_signal_to_rust("SELL", exit_opt, pos.side)
                to_close.append(i)
                
        for i in sorted(to_close, reverse=True):
            self.positions.pop(i)
            
    async def flatten_all(self, reason: str):
        if not self.positions: return
        for pos in self.positions[:]:
            if pos.contract:
                from ib_insync import MarketOrder
                self.ib.placeOrder(pos.contract, MarketOrder("SELL", pos.qty))
                tickers = self.ib.reqTickers(pos.contract)
                cbid = float(tickers[0].bid) if tickers and tickers[0].bid else 0.0
                exit_opt = {
                    "bid": cbid, "ask": cbid * 1.01,
                    "underlying": pos.ticker,
                    "expiry": pos.symbol.split("_")[1],
                    "right": pos.symbol.split("_")[2],
                    "strike": float(pos.symbol.split("_")[3]),
                }
                self.send_signal_to_rust("SELL", exit_opt, pos.side)
                await asyncio.sleep(0.5)
        self.positions.clear()
        
    def write_warroom_state(self, reading: SynthVixReading):
        state = {
            "brain": {
                "connected": self.ib.isConnected(),
                "session_mode": "BOTH",
                "vix_now": reading.real,
                "prior_day_low": 0,
                "prior_day_close": 0,
                "morning_spike_fired": False,
                "afternoon_spike_fired": False,
                "eod_put_fired": False,
                "active_signals": [],
                "signal_log": [
                    f"VIX: {reading.real:.2f} | Synth: {reading.synthetic:.2f} | Delta: {reading.delta:+.3f}",
                    f"Direction: {self.direction.direction.upper()} (streak: {self.direction.streak})",
                    f"Open Positions: {len(self.positions)} | PnL: ${self.total_pnl:.2f}"
                ]
            },
            "synth": {
                "synthetic_vix": reading.synthetic,
                "real_vix": reading.real,
                "delta": reading.delta,
                "strikes_t1": 150,
                "strikes_t2": 250,
                "gpu_us": 120,
                "last_update": time.time()
            }
        }
        
        for p in self.positions:
            state["brain"]["active_signals"].append({
                "signal_key": p.symbol,
                "signal_type": f"{p.ticker} {p.side.upper()}",
                "entry_time": p.entry_time.timestamp(),
                "limit_price": p.entry_price,
                "trigger_vix": reading.real,
                "peak_vix": reading.real,
                "phase": 1,
                "active": True
            })
            
        try:
            with open("athena_protocol/warroom.json", "w") as f:
                json.dump(state, f)
        except Exception:
            pass
    async def listen_for_synth_vix(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", UDP_LISTEN_PORT))
        sock.setblocking(False)
        while True:
            try:
                data = await asyncio.get_event_loop().sock_recv(sock, 1024)
                msg = data.decode().strip()
                if msg.startswith("SYNTH_VIX,"):
                    parts = msg.split(",")
                    if len(parts) >= 5:
                        reading = SynthVixReading(
                            timestamp=int(parts[4]) / 1000.0,
                            synthetic=float(parts[1]),
                            real=float(parts[2]),
                            delta=float(parts[3]),
                        )
                        await self.evaluate_signal(reading)
            except BlockingIOError:
                await asyncio.sleep(0.5)
            except Exception as e:
                await asyncio.sleep(1.0)
                
    def print_status(self):
        print(f"\n{'='*60}")
        print(f"  BREATH TRADER — Status")
        print(f"  Open Positions: {len(self.positions)}")
        print(f"  Total P&L: ${self.total_pnl:.2f}")
        print(f"  Direction: {self.direction.direction}")
        print(f"{'='*60}\n")
        
    async def status_loop(self):
        while True:
            await asyncio.sleep(60)
            self.print_status()
            
    async def vix_poll_loop(self):
        from ib_insync import Index
        vix = Index("VIX", "CBOE")
        try: await self.ib.qualifyContractsAsync(vix)
        except Exception: return
        vix_ticker = self.ib.reqMktData(vix, "", False, False)
        last_vix = 0.0
        while True:
            await asyncio.sleep(15)
            try:
                current_vix = float(vix_ticker.last or vix_ticker.close or 0)
                if current_vix <= 0: continue
                delta = current_vix - last_vix if last_vix > 0 else 0.0
                last_vix = current_vix
                if abs(delta) < 0.001: continue
                reading = SynthVixReading(timestamp=time.time(), synthetic=current_vix, real=current_vix, delta=delta)
                await self.evaluate_signal(reading)
            except Exception: pass
            
    async def run(self):
        print("=" * 62)
        print("  BREATH TRADER — VIXY & SOXS")
        print("=" * 62)
        try:
            await self.connect()
            await self.setup_etfs()
            self.print_status()
            await asyncio.gather(self.vix_poll_loop(), self.listen_for_synth_vix(), self.status_loop())
        except ConnectionRefusedError:
            print("[BRAIN] CONNECTION REFUSED")
        except KeyboardInterrupt:
            await self.flatten_all("SHUTDOWN")
        finally:
            self.rust_sock.close()
            if self.ib.isConnected(): self.ib.disconnect()

async def main():
    trader = BreathTrader()
    await trader.run()

if __name__ == "__main__":
    try:
        _loop.run_until_complete(_loop.create_task(main()))
    except KeyboardInterrupt: pass
    finally: _loop.close()
