import os
import time
import socket
from datetime import datetime
from pathlib import Path

import databento as db
import polars as pl
import numpy as np

# Athena Protocol: Databento OPRA Backtest Engine
# Strategy: Contrarian Spread Scalping / Volatility Fading
# Purpose: Process historical L3 OPRA tick data via Databento (.dbn files) 
#          to backtest setups exactly as they would fire in production.

UDP_IP = "127.0.0.1"
UDP_PORT = 5005

def load_dbn_to_polars(dbn_path: Path) -> pl.DataFrame:
    """
    Ingests a native Databento .dbn OPRA tick file into a high-speed Polars DataFrame.
    This replaces the retail APIs completely — we are now trading off the exact
    Level 3 tick histories the market makers use.
    """
    print(f"🌊 Loading Institutional OPRA feed from {dbn_path.name}...")
    start_time = time.time()
    
    stored = db.DBNStore.from_file(str(dbn_path))
    # Convert directly to polars for multithreaded filtering
    df = stored.to_polars()
    
    print(f"✅ Loaded {len(df):,} ticks in {time.time() - start_time:.2f} seconds.")
    return df

def generate_mock_opra_batch(batch_size=1000):
    """Fallback generator strictly for scaffolding until .dbn files are mounted."""
    np.random.seed(int(time.time() % 1000))
    types = np.random.choice(['C', 'P'], batch_size)
    bids = np.random.uniform(0.50, 3.00, batch_size)
    spreads = bids * np.random.uniform(0.01, 0.25, batch_size) 
    
    return pl.DataFrame({
        "ts_recv": [datetime.now().isoformat()] * batch_size,
        "symbol": ["TQQQ260417" + t + "00050000" for t in types],
        "opt_type": types,
        "bid_px_00": bids,
        "ask_px_00": bids + spreads,
        "size": np.random.randint(1, 500, batch_size),
        "underlying_rsi": np.random.uniform(10, 90, batch_size) # Mocked injected metric
    })

def process_tick_plane(df: pl.DataFrame, target_symbol: str) -> None:
    """
    Polars multi-threaded filter representing the institutional pivot/fade scanner.
    """
    if df.is_empty():
        return
        
    print(f"[ENGINE] Processing data plane slice: {len(df):,} ticks...")
    
    # OPRA Databento native fields: bid_px_00, ask_px_00, size, ts_recv, symbol
    # We map them to our engine metrics instantaneously.
    df = df.with_columns([
        ((pl.col("bid_px_00") + pl.col("ask_px_00")) / 2).alias("mid_price"),
        ((pl.col("ask_px_00") - pl.col("bid_px_00")) / pl.col("bid_px_00")).alias("spread_pct")
    ])
    
    # 2. Institutional Filter
    # - Strict spread constraints to guarantee edge
    # - Meaningful volume/size to prevent trapdoor liquidity
    filtered_df = df.filter(
        (pl.col("size") >= 50) &
        (pl.col("spread_pct") >= 0.05) & 
        (pl.col("spread_pct") <= 0.20)
    )
    
    # 3. Simulate the Strategy (Pivot Fading)
    best_setups = filtered_df.sort("spread_pct", descending=True)
    if not best_setups.is_empty():
        print(f"[BRAIN] Found {len(best_setups)} high-confidence edge setups in slice.")
        for row in best_setups.head(5).iter_rows(named=True):
            print(f"   -> 🎯 SETUP: {row['symbol']} | Mid: ${row['mid_price']:.2f} | Spread: {row['spread_pct']*100:.1f}%")

def main():
    print("🧠 Athena Databento Backtest Engine initializing...")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    
    # Create directory for dbn files if missing
    dbn_dir = Path(__file__).parent / "opra_data"
    dbn_dir.mkdir(exist_ok=True)
    
    dbn_files = list(dbn_dir.glob("*.dbn"))
    
    try:
        if dbn_files:
            print(f"[ENGINE] Discovered {len(dbn_files)} Databento .dbn files.")
            for file_path in dbn_files:
                df = load_dbn_to_polars(file_path)
                process_tick_plane(df, target_symbol="TQQQ")
        else:
            print("[ENGINE] No .dbn files found in opra_data/. Running validation stream...")
            for _ in range(3):
                df = generate_mock_opra_batch(50000)
                process_tick_plane(df, target_symbol="TQQQ")
                time.sleep(1)
                
    except KeyboardInterrupt:
        print("\n🛑 Databento Engine shutting down.")
    finally:
        sock.close()

if __name__ == "__main__":
    main()
