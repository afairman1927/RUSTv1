"""
Athena Darkpool Telemetry (EOD Volume Surges)
─────────────────────────────────────────────────────────
Listens for massive end-of-day (3:45pm - 3:55pm) institutional volume sweeps
on heavy ITM SPY / SPX options and signals the operator via Telegram.
Client ID: 131
"""

import asyncio
import os
import sys
import requests
from datetime import datetime
import pytz
from dotenv import load_dotenv

from ib_insync import IB, Index, Option, util

util.patchAsyncio()
load_dotenv()

IB_HOST = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT = int(os.getenv("IB_PORT", "4002"))
IB_CLIENT_ID = 131

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
EST = pytz.timezone("US/Eastern")

class DarkPoolTelemetry:
    def __init__(self):
        self.ib = IB()
        self.tracking_contracts = []
        self.base_volumes = {}

    async def connect(self):
        print(f"[TELEMETRY] Connecting to IB Gateway on {IB_HOST}:{IB_PORT} (Client {IB_CLIENT_ID})...")
        await self.ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID, timeout=10)
        self.ib.reqMarketDataType(1)
        print("[TELEMETRY] Online. Scanning for institutional sweep signatures...")

    def send_telegram_alert(self, message: str):
        print(f"\n[TELEGRAM ALERT PENDING] {message}\n")
        if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
            print("[TELEMETRY] Cannot send Telegram message: Bot Token or Chat ID not set in .env")
            return
        
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        payload = {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": f"🦇 **DARKPOOL SWEEP ALERT** 🦇\n\n{message}",
            "parse_mode": "Markdown"
        }
        try:
            r = requests.post(url, json=payload, timeout=5)
            r.raise_for_status()
        except Exception as e:
            print(f"[TELEMETRY] Telegram dispatch failed: {e}")

    async def run(self):
        await self.connect()
        
        # Track SPY to get the spot price
        spy = __import__('ib_insync').Stock('SPY', 'SMART', 'USD')
        self.ib.qualifyContracts(spy)
        
        print("[TELEMETRY] Loaded SPY monitoring. Awaiting end-of-day window (3:45 PM - 3:55 PM EST).")
        
        while True:
            now = datetime.now(EST)
            
            # 1. Only scan for massive volume sweeps in the final 15 minutes of RTH
            # 3:45 PM = 15, 45 minute
            if now.hour == 15 and 45 <= now.minute <= 59:
                await self.scan_eod_sweeps(spy)
            
            await asyncio.sleep(60)

    async def scan_eod_sweeps(self, spy: __import__('ib_insync').Contract):
        now = datetime.now(EST)
        ticker = self.ib.reqMktData(spy, "", False, False)
        await asyncio.sleep(2) # accumulate ticks
        
        spot = ticker.last if ticker.last and ticker.last > 0 else ticker.close
        if not spot:
            return
            
        print(f"[TELEMETRY] Submitting EOD Volume Scan at SPY Spot: {spot}")
        
        # Request near-expiry options chains dynamically based on spot
        chains = await self.ib.reqSecDefOptParamsAsync(spy.symbol, '', spy.secType, spy.conId)
        if not chains:
            return
            
        smart_chain = next((c for c in chains if c.tradingClass == 'SPY' and c.exchange == 'SMART'), None)
        if not smart_chain:
            return

        # Next 2 expirations
        expirations = sorted(smart_chain.expirations)[:1]
        
        # Look at deep ITM calls and puts (where institutions hide dark pool synthetics)
        strikes = [s for s in smart_chain.strikes if spot * 0.90 <= s <= spot * 1.10]
        
        contracts = [Option('SPY', expirations[0], s, 'C', 'SMART', 'USD') for s in strikes] + \
                    [Option('SPY', expirations[0], s, 'P', 'SMART', 'USD') for s in strikes]
                    
        contracts = await self.ib.qualifyContractsAsync(*contracts)
        tickers = self.ib.reqTickers(*contracts)
        
        # Look for heavy institutional blocks print in the volume
        for tk in tickers:
            if not tk.volume or tk.volume < 1:
                continue
                
            prev_vol = self.base_volumes.get(tk.contract.conId, 0)
            self.base_volumes[tk.contract.conId] = tk.volume
            
            # If a contract spiked by over 5000 volume in the span of 60 seconds at 3:55 PM:
            if prev_vol > 0 and (tk.volume - prev_vol) > 5000:
                right_text = "CALL" if tk.contract.right == "C" else "PUT"
                itm_otm = "ITM" if (tk.contract.right == "C" and spot > tk.contract.strike) or (tk.contract.right == "P" and spot < tk.contract.strike) else "OTM"
                
                alert_text = (
                    f"Massive EOD Print Detected!\n"
                    f"Symbol: SPY {tk.contract.lastTradeDateOrContractMonth} {tk.contract.strike} {right_text} ({itm_otm})\n"
                    f"Volume Spike: +{tk.volume - prev_vol} contracts\n"
                    f"Total Volume: {tk.volume}\n"
                    f"Time: {now.strftime('%H:%M:%S')}"
                )
                self.send_telegram_alert(alert_text)


if __name__ == "__main__":
    try:
        telemetry = DarkPoolTelemetry()
        asyncio.get_event_loop().run_until_complete(telemetry.run())
    except KeyboardInterrupt:
        print("[TELEMETRY] Shutting down.")
