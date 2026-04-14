import asyncio
import websockets
import json
import os
import time
import socket
import polars as pl
import numpy as np
from dotenv import load_dotenv

# Load API Keys
load_dotenv()
ALPACA_API_KEY = os.getenv("ALPACA_API_KEY")
ALPACA_SECRET_KEY = os.getenv("ALPACA_SECRET_KEY")

# Athena Protocol Settings
UDP_IP = "127.0.0.1"
UDP_PORT = 5005
TARGET_UNDERLYING = "TQQQ"
BATCH_INTERVAL_SEC = 0.25  # Process options data every 250ms

# Global State
underlying_prices = []
current_rsi = 50.0
options_buffer = []

def calculate_rsi(prices, period=14):
    """Calculates RSI for the underlying asset."""
    if len(prices) < period + 1:
        return 50.0
    
    deltas = np.diff(prices)
    gains = np.where(deltas > 0, deltas, 0)
    losses = np.where(deltas < 0, -deltas, 0)
    
    avg_gain = np.mean(gains[-period:])
    avg_loss = np.mean(losses[-period:])
    
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))

def process_polars_batch(sock):
    """Flushes the buffer into Polars and processes the Contrarian Spread strategy."""
    global options_buffer, current_rsi
    
    if not options_buffer:
        return

    # 1. Flush buffer to Polars DataFrame
    df = pl.DataFrame(options_buffer)
    options_buffer = [] # Clear buffer instantly to keep catching new data
    
    # Ensure required columns exist
    if "bid" not in df.columns or "ask" not in df.columns:
        return

    # 2. Vectorized Math: Mid Price and Spread %
    df = df.with_columns([
        ((pl.col("bid") + pl.col("ask")) / 2).alias("mid_price"),
        ((pl.col("ask") - pl.col("bid")) / pl.col("bid")).alias("spread_pct"),
        pl.lit(current_rsi).alias("underlying_rsi") # Inject current RSI state
    ])
    
    # 3. Apply the "Breath" Logic
    filtered_df = df.filter(
        (pl.col("bid_size") >= 10) &  # Ensure some liquidity
        (pl.col("spread_pct") >= 0.05) & 
        (pl.col("spread_pct") <= 0.20)
    ).filter(
        # CONDITION A: Buy CALLS on the way down (RSI < 30)
        ((pl.col("opt_type") == "C") & (pl.col("underlying_rsi") < 30)) |
        # CONDITION B: Buy PUTS on the way up (RSI > 70)
        ((pl.col("opt_type") == "P") & (pl.col("underlying_rsi") > 70))
    )
    
    # 4. Route valid signals
    if not filtered_df.is_empty():
        best_setups = filtered_df.sort("spread_pct", descending=True)
        
        for row in best_setups.iter_rows(named=True):
            limit_price = round(row["mid_price"], 2)
            if limit_price <= 0: continue
            
            signal = f"BUY,{row['symbol']},{limit_price},{row['spread_pct']:.2f},{time.time()}"
            sock.sendto(bytes(signal, "utf-8"), (UDP_IP, UDP_PORT))
            
            print(f"[BRAIN] ⚡ LIVE SIGNAL FIRED: {row['opt_type']} | RSI: {row['underlying_rsi']:.1f} | Spread: {row['spread_pct']*100:.1f}% -> {signal}")
            break # Only fire the best setup per batch to prevent spam

async def process_batches(sock):
    """Background task that triggers Polars processing every BATCH_INTERVAL_SEC."""
    while True:
        await asyncio.sleep(BATCH_INTERVAL_SEC)
        process_polars_batch(sock)

async def alpaca_stream():
    """Connects to Alpaca's live websocket for OPRA and Equity data."""
    global current_rsi
    
    # Alpaca Options Stream URL
    stream_url = "wss://stream.data.alpaca.markets/v1beta1/options"
    
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    
    async with websockets.connect(stream_url) as ws:
        # 1. Authenticate
        auth_message = {
            "action": "auth",
            "key": ALPACA_API_KEY,
            "secret": ALPACA_SECRET_KEY
        }
        await ws.send(json.dumps(auth_message))
        auth_response = await ws.recv()
        print(f"🔑 Auth Response: {auth_response}")
        
        # 2. Subscribe to TQQQ underlying and TQQQ options
        sub_message = {
            "action": "subscribe",
            "quotes": [TARGET_UNDERLYING], # Underlying quotes
            "option_quotes": [TARGET_UNDERLYING] # All options for TQQQ
        }
        await ws.send(json.dumps(sub_message))
        sub_response = await ws.recv()
        print(f"📡 Subscription Response: {sub_response}")
        
        # Start the background batch processor
        asyncio.create_task(process_batches(sock))
        
        print("🌊 Listening to LIVE OPRA Firehose...")
        
        # 3. Listen to the stream
        while True:
            try:
                message = await ws.recv()
                data = json.loads(message)
                
                for event in data:
                    msg_type = event.get("T")
                    
                    # Handle Underlying Quote (Update RSI)
                    if msg_type == "q" and event.get("S") == TARGET_UNDERLYING:
                        mid = (event.get("bp", 0) + event.get("ap", 0)) / 2
                        if mid > 0:
                            underlying_prices.append(mid)
                            # Keep array size manageable
                            if len(underlying_prices) > 100:
                                underlying_prices.pop(0)
                            current_rsi = calculate_rsi(underlying_prices)
                            
                    # Handle Option Quote (Add to Buffer)
                    elif msg_type == "q" and len(event.get("S", "")) > 10:
                        symbol = event.get("S")
                        # Basic OSI parsing: TQQQ260417C00050000 -> 'C' or 'P' is at index 10 (roughly)
                        # We'll extract 'C' or 'P' based on standard OSI format
                        opt_type = "C" if "C" in symbol[len(TARGET_UNDERLYING):] else "P"
                        
                        options_buffer.append({
                            "symbol": symbol,
                            "opt_type": opt_type,
                            "bid": event.get("bp", 0),
                            "ask": event.get("ap", 0),
                            "bid_size": event.get("bs", 0),
                            "ask_size": event.get("as", 0)
                        })
                        
            except Exception as e:
                print(f"⚠️ Stream Error: {e}")
                await asyncio.sleep(1)

def main():
    print("🚀 Athena Brain (Live Alpaca Engine) initializing...")
    if not ALPACA_API_KEY:
        print("❌ Missing Alpaca API Keys in .env!")
        return
        
    try:
        asyncio.run(alpaca_stream())
    except KeyboardInterrupt:
        print("\n🛑 Athena Brain shutting down.")

if __name__ == "__main__":
    main()
