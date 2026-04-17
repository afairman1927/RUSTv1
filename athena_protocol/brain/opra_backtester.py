"""
ATHENA OPRA Backtester — Replay historical OPRA quotes through the BOX + Grid Sniper strategy.

Features:
  1. Loads parquet files from opra_vault/
  2. Builds 1-minute candles from raw tick data
  3. Runs the BOX method (4-6 candle lookback) to find entry/exit zones
  4. Simulates layered grid bids (stealth bidder logic)
  5. Tracks simulated positions with theta-aware exit logic
  6. Self-learning: runs a parameter sweep and saves the best config

Usage:
  python opra_backtester.py                          # Run with defaults
  python opra_backtester.py --optimize               # Run parameter optimization (self-learn)
  python opra_backtester.py --symbol TQQQ260417C00055000  # Specific contract
  python opra_backtester.py --data-dir /path/to/opra_vault
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from itertools import product
from pathlib import Path

import numpy as np
import polars as pl

# ── Default Data Paths ───────────────────────────────────────────
DEFAULT_OPRA_DIR = Path(__file__).resolve().parents[2].parent / "opra_vault"
RESULTS_DIR = Path(__file__).resolve().parent / "backtest_results"
LEARNED_CONFIG_PATH = Path(__file__).resolve().parent / "learned_params.json"


# ═══════════════════════════════════════════════════════════════════
# DATA LOADING
# ═══════════════════════════════════════════════════════════════════

def load_opra_vault(data_dir: Path, date_filter: str = None) -> pl.DataFrame:
    """Load all parquet files from the OPRA vault into a single DataFrame."""
    parquet_files = sorted(data_dir.glob("quotes_*.parquet"))

    if date_filter:
        parquet_files = [f for f in parquet_files if date_filter in f.name]

    if not parquet_files:
        raise FileNotFoundError(f"No parquet files found in {data_dir}")

    print(f"[BACKTEST] Loading {len(parquet_files)} parquet files from {data_dir}")

    dfs = []
    for f in parquet_files:
        try:
            df = pl.read_parquet(str(f))
            dfs.append(df)
        except Exception as e:
            print(f"  Warning: Failed to read {f.name}: {e}")

    if not dfs:
        raise RuntimeError("No valid parquet files loaded")

    combined = pl.concat(dfs)
    combined = combined.sort("timestamp")

    print(f"[BACKTEST] Loaded {combined.shape[0]:,} quotes across {len(parquet_files)} files")
    print(f"[BACKTEST] Time range: {combined['timestamp'].min()} -> {combined['timestamp'].max()}")
    print(f"[BACKTEST] Unique symbols: {combined['symbol'].n_unique()}")

    return combined


def list_symbols(df: pl.DataFrame) -> list[dict]:
    """List all symbols with their quote count and average spread."""
    summary = (
        df.group_by("symbol")
        .agg([
            pl.len().alias("quote_count"),
            ((pl.col("ask_price") - pl.col("bid_price")) / pl.col("bid_price")).mean().alias("avg_spread_pct"),
            pl.col("bid_price").mean().alias("avg_bid"),
            pl.col("ask_price").mean().alias("avg_ask"),
            pl.col("bid_size").mean().alias("avg_bid_size"),
            pl.col("ask_size").mean().alias("avg_ask_size"),
        ])
        .sort("quote_count", descending=True)
    )
    return summary.to_dicts()


# ═══════════════════════════════════════════════════════════════════
# CANDLE BUILDING
# ═══════════════════════════════════════════════════════════════════

def build_1m_candles(df: pl.DataFrame, symbol: str) -> pl.DataFrame:
    """Build 1-minute OHLCV candles from raw tick data for a single symbol."""
    sym_df = df.filter(pl.col("symbol") == symbol).sort("timestamp")

    if sym_df.is_empty():
        return pl.DataFrame()

    # Use mid-price as the "price" for candle formation
    sym_df = sym_df.with_columns([
        ((pl.col("bid_price") + pl.col("ask_price")) / 2).alias("mid_price"),
        (pl.col("ask_price") - pl.col("bid_price")).alias("spread"),
    ])

    # Truncate timestamp to 1-minute intervals
    candles = (
        sym_df
        .with_columns([
            pl.col("timestamp").dt.truncate("1m").alias("candle_time"),
        ])
        .group_by("candle_time")
        .agg([
            pl.col("mid_price").first().alias("open"),
            pl.col("mid_price").max().alias("high"),
            pl.col("mid_price").min().alias("low"),
            pl.col("mid_price").last().alias("close"),
            pl.col("bid_size").sum().alias("volume"),
            pl.col("spread").mean().alias("avg_spread"),
            pl.col("bid_price").last().alias("last_bid"),
            pl.col("ask_price").last().alias("last_ask"),
            pl.col("bid_size").last().alias("last_bid_size"),
            pl.col("ask_size").last().alias("last_ask_size"),
            pl.len().alias("tick_count"),
        ])
        .sort("candle_time")
    )

    return candles


# ═══════════════════════════════════════════════════════════════════
# BOX METHOD
# ═══════════════════════════════════════════════════════════════════

def calculate_box(candles: pl.DataFrame, index: int, lookback: int = 5) -> dict:
    """Calculate the BOX high/low/mid from the last N candles at a given index."""
    start = max(0, index - lookback)
    window = candles[start:index]

    if window.is_empty() or len(window) < 3:
        return None

    box_high = window["high"].max()
    box_low = window["low"].min()
    box_range = box_high - box_low

    if box_range <= 0:
        return None

    return {
        "box_high": box_high,
        "box_low": box_low,
        "box_mid": (box_high + box_low) / 2,
        "box_range": box_range,
        "candle_count": len(window),
        "avg_volume": window["volume"].mean(),
    }


# ═══════════════════════════════════════════════════════════════════
# GRID SNIPER (Layered Bids)
# ═══════════════════════════════════════════════════════════════════

def generate_layered_bids(
    current_bid: float,
    box_low: float,
    buying_power: float,
    num_layers: int = 3,
) -> list[dict]:
    """
    Generate layered bids between current bid and box floor.
    This is the grid sniper logic from the user's Python script.
    """
    floor = min(current_bid, box_low)
    if floor <= 0 or current_bid <= 0:
        return []

    price_steps = np.linspace(current_bid * 0.998, floor, num_layers)
    position_size = (buying_power * 0.95) / num_layers

    layers = []
    for price in price_steps:
        price = round(float(price), 2)
        if price <= 0:
            continue
        # For options: 1 contract = 100 shares, price is per-share
        qty = max(1, int(position_size / (price * 100)))
        layers.append({
            "side": "buy",
            "type": "limit",
            "price": price,
            "qty": qty,
        })

    return layers


# ═══════════════════════════════════════════════════════════════════
# POSITION SIMULATION
# ═══════════════════════════════════════════════════════════════════

class SimulatedPosition:
    def __init__(self, symbol, entry_price, qty, entry_time, box_high, commission=0.0):
        self.symbol = symbol
        self.entry_price = entry_price
        self.qty = qty
        self.entry_time = entry_time
        self.box_high = box_high  # Expected exit target
        self.commission = commission
        self.exit_price = None
        self.exit_time = None
        self.exit_reason = None
        self.high_water = entry_price
        self.hold_candles = 0

    @property
    def is_open(self):
        return self.exit_price is None

    @property
    def gross_pnl(self):
        price = self.exit_price or self.entry_price
        return (price - self.entry_price) * 100 * self.qty

    @property
    def net_pnl(self):
        return self.gross_pnl - (self.commission * 2 * self.qty)

    @property
    def roi_pct(self):
        capital = self.entry_price * 100 * self.qty
        if capital <= 0:
            return 0
        return (self.net_pnl / capital) * 100

    def close(self, price, time, reason):
        self.exit_price = price
        self.exit_time = time
        self.exit_reason = reason


# ═══════════════════════════════════════════════════════════════════
# BACKTESTER ENGINE
# ═══════════════════════════════════════════════════════════════════

class BacktestParams:
    """All tunable parameters for the backtest."""
    def __init__(self, **kwargs):
        # BOX method
        self.box_lookback = kwargs.get("box_lookback", 5)
        # Entry filters
        self.min_spread_pct = kwargs.get("min_spread_pct", 0.05)
        self.max_spread_pct = kwargs.get("max_spread_pct", 0.25)
        self.min_bid_size = kwargs.get("min_bid_size", 5)
        self.buy_zone_pct = kwargs.get("buy_zone_pct", 0.15)  # Bottom 15% of box
        # Exit
        self.sell_zone_pct = kwargs.get("sell_zone_pct", 0.10)  # Top 10% of box
        self.box_ceiling_pct = kwargs.get("box_ceiling_pct", 0.97)
        self.stop_loss_pct = kwargs.get("stop_loss_pct", -0.30)
        self.max_hold_candles = kwargs.get("max_hold_candles", 15)
        self.profit_take_pct = kwargs.get("profit_take_pct", 0.10)
        # Grid
        self.grid_layers = kwargs.get("grid_layers", 3)
        # Account
        self.starting_cash = kwargs.get("starting_cash", 5000)
        self.commission_per_contract = kwargs.get("commission_per_contract", 0.0)
        self.max_concurrent_positions = kwargs.get("max_concurrent_positions", 3)

    def to_dict(self):
        return self.__dict__.copy()

    def __repr__(self):
        return f"BacktestParams({self.to_dict()})"


def run_backtest(
    candles: pl.DataFrame,
    symbol: str,
    params: BacktestParams,
) -> dict:
    """
    Run a single backtest over 1-minute candle data.

    Returns a results dict with trades, P&L, and performance metrics.
    """
    if candles.is_empty() or len(candles) < params.box_lookback + 2:
        return {"error": "Insufficient candle data", "trades": [], "net_pnl": 0}

    trades = []
    positions = []
    cash = params.starting_cash
    peak_cash = cash

    candle_list = candles.to_dicts()

    for i in range(params.box_lookback + 1, len(candle_list)):
        candle = candle_list[i]
        current_bid = candle["last_bid"]
        current_ask = candle["last_ask"]
        current_time = candle["candle_time"]
        current_spread = candle["avg_spread"]

        if current_bid <= 0 or current_ask <= 0:
            continue

        spread_pct = (current_ask - current_bid) / current_bid if current_bid > 0 else 0

        # ── Evaluate existing positions ──────────────────────────
        for pos in positions:
            if not pos.is_open:
                continue
            pos.hold_candles += 1
            pos.high_water = max(pos.high_water, current_bid)

            current_pnl_pct = (current_bid - pos.entry_price) / pos.entry_price if pos.entry_price > 0 else 0

            # Exit conditions (priority order):
            # 1. Price at or above box ceiling
            if current_bid >= pos.box_high * params.box_ceiling_pct:
                pos.close(current_bid, current_time, "box_ceiling")
                cash += pos.entry_price * 100 * pos.qty + pos.net_pnl
                continue

            # 2. Profit target hit
            if current_pnl_pct >= params.profit_take_pct:
                pos.close(current_bid, current_time, "profit_target")
                cash += pos.entry_price * 100 * pos.qty + pos.net_pnl
                continue

            # 3. Stop loss
            if current_pnl_pct <= params.stop_loss_pct:
                pos.close(current_bid, current_time, "stop_loss")
                cash += pos.entry_price * 100 * pos.qty + pos.net_pnl
                continue

            # 4. Max hold time (theta tier forced exit)
            if pos.hold_candles >= params.max_hold_candles:
                pos.close(current_bid, current_time, "max_hold")
                cash += pos.entry_price * 100 * pos.qty + pos.net_pnl
                continue

        # ── Check for new entries ────────────────────────────────
        open_positions = [p for p in positions if p.is_open]
        if len(open_positions) >= params.max_concurrent_positions:
            continue

        # Spread filter
        if spread_pct < params.min_spread_pct or spread_pct > params.max_spread_pct:
            continue

        # Bid size filter
        if candle.get("last_bid_size", 0) < params.min_bid_size:
            continue

        # BOX calculation
        box = calculate_box(candles, i, params.box_lookback)
        if box is None:
            continue

        # Is price in the buy zone?
        box_position = (current_bid - box["box_low"]) / box["box_range"] if box["box_range"] > 0 else 0.5
        if box_position > params.buy_zone_pct:
            continue  # Not in buy zone

        # Expected profit must be meaningful
        expected_exit = box["box_high"] * params.box_ceiling_pct
        expected_profit_pct = (expected_exit - current_bid) / current_bid if current_bid > 0 else 0
        if expected_profit_pct < 0.02:
            continue  # Less than 2% expected — skip

        # Cash check (no margin)
        cost_per_contract = current_bid * 100
        if cost_per_contract <= 0 or cost_per_contract > cash:
            continue

        # Grid layered entry
        grid_bids = generate_layered_bids(
            current_bid, box["box_low"], cash, params.grid_layers
        )

        # Simulate: take the first layer bid that "fills" (price <= current ask)
        for bid in grid_bids:
            if bid["price"] <= current_ask and bid["qty"] > 0:
                entry_cost = bid["price"] * 100 * bid["qty"]
                if entry_cost > cash:
                    continue

                pos = SimulatedPosition(
                    symbol=symbol,
                    entry_price=bid["price"],
                    qty=bid["qty"],
                    entry_time=current_time,
                    box_high=box["box_high"],
                    commission=params.commission_per_contract,
                )
                positions.append(pos)
                cash -= entry_cost
                break

    # Close any remaining open positions at last known bid
    last_candle = candle_list[-1]
    for pos in positions:
        if pos.is_open:
            pos.close(last_candle["last_bid"], last_candle["candle_time"], "eod_close")
            cash += pos.entry_price * 100 * pos.qty + pos.net_pnl

    # ── Compile results ──────────────────────────────────────────
    closed_trades = [p for p in positions if not p.is_open]
    total_net_pnl = sum(p.net_pnl for p in closed_trades)
    total_gross_pnl = sum(p.gross_pnl for p in closed_trades)
    wins = [p for p in closed_trades if p.net_pnl > 0]
    losses = [p for p in closed_trades if p.net_pnl <= 0]

    trade_records = []
    for p in closed_trades:
        trade_records.append({
            "symbol": p.symbol,
            "entry_price": p.entry_price,
            "exit_price": p.exit_price,
            "qty": p.qty,
            "entry_time": str(p.entry_time),
            "exit_time": str(p.exit_time),
            "exit_reason": p.exit_reason,
            "gross_pnl": round(p.gross_pnl, 2),
            "net_pnl": round(p.net_pnl, 2),
            "roi_pct": round(p.roi_pct, 2),
            "hold_candles": p.hold_candles,
            "high_water": p.high_water,
        })

    result = {
        "symbol": symbol,
        "params": params.to_dict(),
        "total_trades": len(closed_trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": len(wins) / len(closed_trades) * 100 if closed_trades else 0,
        "total_gross_pnl": round(total_gross_pnl, 2),
        "total_net_pnl": round(total_net_pnl, 2),
        "total_commission": round(sum(p.commission * 2 * p.qty for p in closed_trades), 2),
        "avg_trade_pnl": round(total_net_pnl / len(closed_trades), 2) if closed_trades else 0,
        "avg_win": round(np.mean([p.net_pnl for p in wins]), 2) if wins else 0,
        "avg_loss": round(np.mean([p.net_pnl for p in losses]), 2) if losses else 0,
        "max_win": round(max((p.net_pnl for p in wins), default=0), 2),
        "max_loss": round(min((p.net_pnl for p in losses), default=0), 2),
        "final_cash": round(cash, 2),
        "return_pct": round((cash - params.starting_cash) / params.starting_cash * 100, 2),
        "avg_hold_candles": round(np.mean([p.hold_candles for p in closed_trades]), 1) if closed_trades else 0,
        "trades": trade_records,
    }

    # Profit factor
    total_wins = sum(p.net_pnl for p in wins) if wins else 0
    total_losses_abs = abs(sum(p.net_pnl for p in losses)) if losses else 0
    result["profit_factor"] = round(total_wins / total_losses_abs, 2) if total_losses_abs > 0 else float("inf")

    # Exit reason breakdown
    reasons = {}
    for p in closed_trades:
        reasons[p.exit_reason] = reasons.get(p.exit_reason, 0) + 1
    result["exit_reasons"] = reasons

    return result


# ═══════════════════════════════════════════════════════════════════
# SELF-LEARNING OPTIMIZER
# ═══════════════════════════════════════════════════════════════════

def optimize_parameters(
    candles: pl.DataFrame,
    symbol: str,
    starting_cash: float = 5000,
) -> dict:
    """
    Grid search over parameter combinations to find the best settings.

    This is the "self-learning" component: the bot tries hundreds of
    parameter combinations and saves the one that produces the best
    risk-adjusted returns.
    """
    param_grid = {
        "box_lookback": [4, 5, 6],
        "buy_zone_pct": [0.10, 0.15, 0.20, 0.25],
        "sell_zone_pct": [0.05, 0.10, 0.15],
        "box_ceiling_pct": [0.95, 0.97, 0.99],
        "profit_take_pct": [0.05, 0.08, 0.10, 0.15, 0.20],
        "stop_loss_pct": [-0.15, -0.25, -0.30],
        "max_hold_candles": [8, 12, 15, 20],
        "grid_layers": [1, 2, 3],
    }

    # Generate all combinations
    keys = list(param_grid.keys())
    values = list(param_grid.values())
    combos = list(product(*values))

    print(f"\n[OPTIMIZE] Running {len(combos):,} parameter combinations for {symbol}...")
    print(f"[OPTIMIZE] Parameters: {', '.join(keys)}")

    best_result = None
    best_score = float("-inf")
    results_log = []
    start_time = time.time()

    for idx, combo in enumerate(combos):
        params_dict = dict(zip(keys, combo))
        params_dict["starting_cash"] = starting_cash
        params_dict["commission_per_contract"] = 0.0  # Paper trading

        params = BacktestParams(**params_dict)
        result = run_backtest(candles, symbol, params)

        # Score: Profit factor × sqrt(trade count) × win_rate
        # This rewards consistent profitability over lucky one-off wins
        trade_count = result.get("total_trades", 0)
        if trade_count < 3:
            score = -999  # Not enough trades to evaluate
        else:
            pf = min(result.get("profit_factor", 0), 10)  # Cap at 10 to avoid inf distortion
            wr = result.get("win_rate", 0) / 100
            score = pf * np.sqrt(trade_count) * wr * (1 + result.get("return_pct", 0) / 100)

        result["optimizer_score"] = round(score, 4)
        results_log.append(result)

        if score > best_score:
            best_score = score
            best_result = result

        # Progress
        if (idx + 1) % 500 == 0 or idx == len(combos) - 1:
            elapsed = time.time() - start_time
            rate = (idx + 1) / elapsed if elapsed > 0 else 0
            print(
                f"  [{idx + 1}/{len(combos)}] "
                f"best_score={best_score:.2f} "
                f"best_pnl=${best_result['total_net_pnl'] if best_result else 0:.2f} "
                f"rate={rate:.0f}/sec"
            )

    elapsed = time.time() - start_time
    print(f"\n[OPTIMIZE] Completed in {elapsed:.1f}s ({len(combos)} combos)")

    # Sort all results by score
    results_log.sort(key=lambda r: r.get("optimizer_score", -999), reverse=True)

    return {
        "best_result": best_result,
        "best_score": best_score,
        "total_combinations": len(combos),
        "elapsed_seconds": round(elapsed, 1),
        "top_10": results_log[:10],
        "symbol": symbol,
    }


def save_learned_params(optimization_result: dict, path: Path = None):
    """Save the best parameters to disk for the live bot to use."""
    path = path or LEARNED_CONFIG_PATH
    best = optimization_result.get("best_result", {})
    params = best.get("params", {})

    learned = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "symbol": optimization_result.get("symbol", ""),
        "optimizer_score": optimization_result.get("best_score", 0),
        "performance": {
            "total_trades": best.get("total_trades", 0),
            "win_rate": best.get("win_rate", 0),
            "profit_factor": best.get("profit_factor", 0),
            "total_net_pnl": best.get("total_net_pnl", 0),
            "return_pct": best.get("return_pct", 0),
            "avg_hold_candles": best.get("avg_hold_candles", 0),
        },
        "params": params,
        "env_overrides": {
            "BOX_CANDLE_LOOKBACK": str(params.get("box_lookback", 5)),
            "STEALTH_TRIGGER_TOLERANCE": str(round(params.get("buy_zone_pct", 0.15) * 0.1, 4)),
            "EXIT_BOX_CEILING_PCT": str(params.get("box_ceiling_pct", 0.97)),
            "THETA_TIER1_MAX_HOLD_MIN": str(params.get("max_hold_candles", 15)),
        },
    }

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(learned, indent=2), encoding="utf-8")
    print(f"\n[LEARNED] Best parameters saved to {path}")
    print(f"  Score:       {learned['optimizer_score']:.2f}")
    print(f"  Win Rate:    {learned['performance']['win_rate']:.1f}%")
    print(f"  Profit Factor: {learned['performance']['profit_factor']:.2f}")
    print(f"  Net P&L:     ${learned['performance']['total_net_pnl']:.2f}")
    print(f"  Return:      {learned['performance']['return_pct']:.2f}%")
    print(f"  Avg Hold:    {learned['performance']['avg_hold_candles']:.1f} candles")

    return learned


# ═══════════════════════════════════════════════════════════════════
# CLI
# ═══════════════════════════════════════════════════════════════════

def print_results(result: dict):
    """Pretty-print backtest results."""
    print("\n" + "=" * 70)
    print(f"  BACKTEST RESULTS: {result.get('symbol', '?')}")
    print("=" * 70)
    print(f"  Total Trades:    {result.get('total_trades', 0)}")
    print(f"  Wins:            {result.get('wins', 0)}")
    print(f"  Losses:          {result.get('losses', 0)}")
    print(f"  Win Rate:        {result.get('win_rate', 0):.1f}%")
    print(f"  Profit Factor:   {result.get('profit_factor', 0):.2f}")
    print()
    print(f"  Gross P&L:       ${result.get('total_gross_pnl', 0):.2f}")
    print(f"  Commission:      ${result.get('total_commission', 0):.2f}")
    print(f"  Net P&L:         ${result.get('total_net_pnl', 0):.2f}")
    print(f"  Return:          {result.get('return_pct', 0):.2f}%")
    print(f"  Final Cash:      ${result.get('final_cash', 0):.2f}")
    print()
    print(f"  Avg Trade P&L:   ${result.get('avg_trade_pnl', 0):.2f}")
    print(f"  Avg Win:         ${result.get('avg_win', 0):.2f}")
    print(f"  Avg Loss:        ${result.get('avg_loss', 0):.2f}")
    print(f"  Max Win:         ${result.get('max_win', 0):.2f}")
    print(f"  Max Loss:        ${result.get('max_loss', 0):.2f}")
    print(f"  Avg Hold:        {result.get('avg_hold_candles', 0):.1f} candles")
    print()
    print(f"  Exit Reasons:    {result.get('exit_reasons', {})}")
    print()

    params = result.get("params", {})
    print("  Parameters:")
    for k, v in params.items():
        print(f"    {k}: {v}")

    print()
    trades = result.get("trades", [])
    if trades:
        print(f"  Trade Log ({len(trades)} trades):")
        print(f"  {'Entry':>8} {'Exit':>8} {'Qty':>4} {'P&L':>8} {'ROI%':>7} {'Hold':>5} {'Reason'}")
        print(f"  {'-' * 8} {'-' * 8} {'-' * 4} {'-' * 8} {'-' * 7} {'-' * 5} {'-' * 12}")
        for t in trades[:30]:  # Show first 30
            print(
                f"  ${t['entry_price']:>7.2f} ${t['exit_price']:>7.2f} "
                f"{t['qty']:>4} ${t['net_pnl']:>7.2f} "
                f"{t['roi_pct']:>6.1f}% {t['hold_candles']:>5} {t['exit_reason']}"
            )
        if len(trades) > 30:
            print(f"  ... {len(trades) - 30} more trades")

    print("=" * 70)


def main():
    parser = argparse.ArgumentParser(description="Athena OPRA Backtester")
    parser.add_argument("--data-dir", type=str, default=str(DEFAULT_OPRA_DIR),
                        help="Path to OPRA parquet vault directory")
    parser.add_argument("--symbol", type=str, default=None,
                        help="Specific OPRA symbol to backtest (auto-selects most active if omitted)")
    parser.add_argument("--date", type=str, default=None,
                        help="Date filter for parquet files (e.g., '2026-04-16')")
    parser.add_argument("--optimize", action="store_true",
                        help="Run parameter optimization (self-learning mode)")
    parser.add_argument("--cash", type=float, default=5000,
                        help="Starting cash balance (no margin)")
    parser.add_argument("--lookback", type=int, default=5,
                        help="BOX method candle lookback (4-6)")
    parser.add_argument("--list-symbols", action="store_true",
                        help="List all symbols in the OPRA data")

    args = parser.parse_args()
    data_dir = Path(args.data_dir)

    if not data_dir.exists():
        print(f"[ERROR] OPRA data directory not found: {data_dir}")
        sys.exit(1)

    # Load data
    df = load_opra_vault(data_dir, date_filter=args.date)

    # List symbols mode
    if args.list_symbols:
        symbols = list_symbols(df)
        print(f"{'Symbol':<30} {'Quotes':>8} {'Avg Spread%':>12} {'Avg Bid':>10}")
        print(f"{'-' * 30} {'-' * 8} {'-' * 12} {'-' * 10}")
        for s in symbols[:50]:
            print(
                f"{s['symbol']:<30} {s['quote_count']:>8} "
                f"{s.get('avg_spread_pct', 0) * 100:>11.2f}% "
                f"${s.get('avg_bid', 0):>9.2f}"
            )
        return

    # Auto-select symbol if not specified
    if args.symbol:
        symbol = args.symbol.upper()
    else:
        symbols = list_symbols(df)
        if not symbols:
            print("[ERROR] No symbols found in data")
            sys.exit(1)
        # Pick the most actively quoted symbol
        symbol = symbols[0]["symbol"]
        print(f"[BACKTEST] Auto-selected most active symbol: {symbol} ({symbols[0]['quote_count']} quotes)")

    # Build candles
    candles = build_1m_candles(df, symbol)
    print(f"[BACKTEST] Built {len(candles)} one-minute candles for {symbol}")

    if len(candles) < 10:
        print("[ERROR] Not enough candle data for meaningful backtest")
        sys.exit(1)

    # Run optimization or single backtest
    if args.optimize:
        opt_result = optimize_parameters(candles, symbol, starting_cash=args.cash)
        best = opt_result.get("best_result")
        if best:
            print_results(best)
            # Save learned parameters
            save_learned_params(opt_result)
            # Save full results
            RESULTS_DIR.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            results_path = RESULTS_DIR / f"optimization_{symbol}_{ts}.json"
            # Don't save trade-level detail in optimization (too large)
            for r in opt_result.get("top_10", []):
                r.pop("trades", None)
            results_path.write_text(json.dumps(opt_result, indent=2, default=str), encoding="utf-8")
            print(f"[OPTIMIZE] Full results saved to {results_path}")
    else:
        params = BacktestParams(
            box_lookback=args.lookback,
            starting_cash=args.cash,
            commission_per_contract=0.0,
        )
        result = run_backtest(candles, symbol, params)
        print_results(result)

        # Save results
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        results_path = RESULTS_DIR / f"backtest_{symbol}_{ts}.json"
        results_path.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
        print(f"[BACKTEST] Results saved to {results_path}")


if __name__ == "__main__":
    main()
