import asyncio
import os
import time
from datetime import datetime
from dotenv import load_dotenv

import asyncio
try:
    loop = asyncio.get_event_loop()
except RuntimeError:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

from ib_insync import IB, Stock, Option, MarketOrder, LimitOrder, util

load_dotenv()

# Load IB-specific Environment Variables
IB_HOST = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT = int(os.getenv("IB_PORT", "4002"))
IB_CLIENT_ID = int(os.getenv("IB_CLIENT_ID", "100"))
IB_ACCOUNT_ID = os.getenv("IB_ACCOUNT_ID", "DUQ248904")

TARGET_UNDERLYING = os.getenv("ATHENA_UNDERLYING", "TQQQ").strip().upper()
UDP_IP = os.getenv("ATHENA_UDP_IP", "127.0.0.1")
UDP_PORT = int(os.getenv("ATHENA_UDP_PORT", "5005"))

# The magical bridge client
ib = IB()

def on_pending_tickers(tickers):
    for ticker in tickers:
        print(f"[IBKR] Ticker updated: {ticker.contract.symbol} Bid: {ticker.bid} Ask: {ticker.ask} Last: {ticker.last}")

async def run_ib_engine():
    print(f"[BRAIN] Connecting to IB TWS/Gateway at {IB_HOST}:{IB_PORT} with Client ID {IB_CLIENT_ID}...")
    
    try:
        # Utilize async connection
        await ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID)
        print(f"[BRAIN] Connected to IBKR Account: {IB_ACCOUNT_ID} successfully.")
    except Exception as e:
        print(f"[BRAIN] CRITICAL ERROR connecting to TWS: {e}\nIs TWS or IB Gateway open and 'Enable ActiveX and Socket Clients' checked?")
        return

    # Assign the ticker callback
    ib.pendingTickersEvent += on_pending_tickers

    # Define the underlying stock
    underlying = Stock(TARGET_UNDERLYING, 'SMART', 'USD')
    
    print(f"[BRAIN] Qualifying {TARGET_UNDERLYING} contract with IBKR...")
    await ib.qualifyContractsAsync(underlying)
    
    print(f"[BRAIN] Requesting live streaming data (NBBO/L2) for {TARGET_UNDERLYING}...")
    # Request delayed data if paper trading doesn't have live subs yet, or live if configured
    ib.reqMarketDataType(1)  # 1 = Live, 3 = Delayed if needed
    ticker = ib.reqMktData(underlying, '', False, False)

    print("[BRAIN] Entering infinite event loop monitoring IBKR streams...")
    while True:
        # Let ib-insync handle all socket operations quietly
        await asyncio.sleep(1)
        
        # Here we will inject our Leapfrog RSI logic using ticker.bid / ticker.ask
        # and ultimately fire the same UDP signal back to Rust!

if __name__ == '__main__':
    try:
        util.patchAsyncio() # Magic patch for nested event loops
        asyncio.run(run_ib_engine())
    except KeyboardInterrupt:
        print("[BRAIN] Disconnecting from IBKR...")
        ib.disconnect()
