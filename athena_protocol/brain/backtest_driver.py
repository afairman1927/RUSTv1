#!/usr/bin/env python3
"""
VIX Mean-Reversion Backtest Driver
====================================

CLI interface for running backtests with parameter optimization.

Modes:
  - single: Run one backtest with default/specified parameters
  - grid_search: Test all parameter combinations, rank by profit factor

Features:
  - Loads data once, caches as Parquets (no repeat API calls)
  - Supports GPU acceleration (Polars multi-threading + optional CuPy)
  - Generates JSON results with full trade log
  - Produces comparison reports (Bollinger vs. Chandelier impact)
  - Suggests parameter tweaks based on sensitivity analysis

Usage:
    # Single backtest
    python backtest_driver.py --start 2026-01-01 --end 2026-05-06 --mode single

    # Grid search (parallel, CPU)
    python backtest_driver.py --start 2026-01-01 --mode grid_search

    # Grid search with GPU acceleration
    python backtest_driver.py --mode grid_search --use-gpu

    # Custom output directory
    python backtest_driver.py --output-dir /tmp/backtest_results
"""

import asyncio
import json
from dataclasses import fields
from pathlib import Path
from datetime import datetime, timedelta
from multiprocessing import Pool, cpu_count
from typing import Dict, List

import click

from backtest_config import (
    BacktestConfig,
    VixMeanRevertParams,
    ChandelierParams,
    generate_param_combinations,
)
from data_loaders import load_all_data
from backtest_engine import run_backtest

# Trimmed 216-combo grid (3^3 × 2^3) — the fast sweep used by --trimmed flag.
# Freezes revert_ticks, atr_multiplier, grace_bars, exit_band_tol at defaults.
TRIMMED_GRID = {
    "bb_std_multiplier":      [1.5, 2.0, 2.5],
    "stop_loss_pct":          [-0.20, -0.40, -0.60],
    "peak_give_back_frac":    [0.30, 0.55, 0.70],
    "max_vvix":               [100, 120],
    "min_term_structure_slope": [-0.05, 0.0],
    "min_entry_premium":      [0.0, 0.10],
}


# ─────────────────────────────────────────────────────────────────────────────
# Result Aggregation & Reporting
# ─────────────────────────────────────────────────────────────────────────────


def compute_summary_metrics(results: Dict) -> Dict:
    """
    Extract key metrics from backtest results.

    Args:
        results: Output from run_backtest()

    Returns:
        Dictionary with summarized metrics
    """
    metrics = results.get("metrics", {})
    trades = results.get("trades", [])

    # Exit reason breakdown
    exit_reasons = {}
    for trade in trades:
        reason = trade.get("exit_reason", "unknown")
        exit_reasons[reason] = exit_reasons.get(reason, 0) + 1

    # Chandelier vs. Bollinger comparison
    chandelier_trades = [t for t in trades if t.get("exit_reason") == "chandelier"]
    bollinger_trades = [t for t in trades if t.get("exit_reason") == "mean_revert"]

    chandelier_avg_pnl = (
        sum(t.get("gross_premium_pnl", 0) for t in chandelier_trades) / len(chandelier_trades)
        if chandelier_trades
        else 0
    )
    bollinger_avg_pnl = (
        sum(t.get("gross_premium_pnl", 0) for t in bollinger_trades) / len(bollinger_trades)
        if bollinger_trades
        else 0
    )

    return {
        "exit_reasons": exit_reasons,
        "chandelier_count": len(chandelier_trades),
        "bollinger_count": len(bollinger_trades),
        "chandelier_avg_pnl": chandelier_avg_pnl,
        "bollinger_avg_pnl": bollinger_avg_pnl,
        "chandelier_impact_pct": (
            ((chandelier_avg_pnl - bollinger_avg_pnl) / abs(bollinger_avg_pnl) * 100)
            if bollinger_avg_pnl != 0
            else 0
        ),
    }


def print_single_backtest_report(results: Dict, summary_metrics: Dict):
    """Pretty-print a single backtest report."""
    metrics = results.get("metrics", {})
    summary = results.get("summary", {})

    print("\n" + "=" * 80)
    print(" " * 20 + "BACKTEST RESULTS SUMMARY")
    print("=" * 80)

    print(f"\nAccount:")
    print(f"  Starting Cash:        ${summary.get('starting_cash', 0):>15,.2f}")
    print(f"  Final Equity:         ${summary.get('final_equity', 0):>15,.2f}")
    print(f"  Total P&L:            ${summary.get('total_pnl', 0):>15,.2f}")
    print(f"  Return %:             {summary.get('return_pct', 0):>15.2f}%")

    print(f"\nTrades:")
    print(f"  Total Trades:         {metrics.get('total_trades', 0):>15,.0f}")
    print(f"  Win Rate:             {metrics.get('win_rate_pct', 0):>15.2f}%")
    print(f"  Avg Trade P&L:        ${metrics.get('avg_trade_pnl', 0):>15,.2f}")
    print(f"  Max Win:              ${metrics.get('max_win', 0):>15,.2f}")
    print(f"  Max Loss:             ${metrics.get('max_loss', 0):>15,.2f}")
    print(f"  Profit Factor:        {metrics.get('profit_factor', 0):>15.2f}x")
    print(f"  Avg Hold (seconds):   {metrics.get('avg_hold_seconds', 0):>15.0f}")

    print(f"\nExit Reason Breakdown:")
    for reason, count in summary_metrics.get("exit_reasons", {}).items():
        pct = (count / metrics.get("total_trades", 1)) * 100
        print(f"  {reason:.<30s}: {count:>5,.0f} ({pct:>6.1f}%)")

    if summary_metrics.get("chandelier_count", 0) > 0:
        print(f"\nChandelier Exit Impact:")
        print(
            f"  Chandelier trades:    {summary_metrics.get('chandelier_count', 0):>15,.0f} "
            f"(avg P&L: ${summary_metrics.get('chandelier_avg_pnl', 0):>8.2f})"
        )
        print(
            f"  Bollinger trades:     {summary_metrics.get('bollinger_count', 0):>15,.0f} "
            f"(avg P&L: ${summary_metrics.get('bollinger_avg_pnl', 0):>8.2f})"
        )
        print(
            f"  Impact:               {summary_metrics.get('chandelier_impact_pct', 0):>15.1f}% better with Chandelier"
        )

    print("=" * 80 + "\n")


def rank_results_by_profit_factor(results_list: List[Dict]) -> List[Dict]:
    """
    Rank backtest results by profit factor (composite metric).

    Scoring:
      score = profit_factor × sqrt(trade_count) × win_rate × (1 + return_pct/100)

    Args:
        results_list: List of backtest result dicts

    Returns:
        Sorted list (highest score first)
    """
    ranked = []

    for results in results_list:
        metrics = results.get("metrics", {})
        summary = results.get("summary", {})

        pf = metrics.get("profit_factor", 0) or 1.0
        trade_count = max(1, metrics.get("total_trades", 0))
        win_rate = max(0, metrics.get("win_rate_pct", 0) / 100)
        return_pct = summary.get("return_pct", 0) / 100

        # Composite score (rewards consistency over lucky one-off wins)
        score = pf * (trade_count**0.5) * win_rate * (1 + return_pct)

        ranked.append(
            {
                "score": score,
                "config": results.get("config", {}),
                "metrics": metrics,
                "summary": summary,
            }
        )

    return sorted(ranked, key=lambda x: x["score"], reverse=True)


def run_backtest_with_config(config: BacktestConfig, data: Dict):
    """
    Run a single backtest with given config and data.

    Args:
        config: BacktestConfig
        data: Dict with keys vix_5min, vix_1min, spx_5min, spx_1min

    Returns:
        Backtest results dict
    """
    return run_backtest(
        config,
        data["vix_5min"],
        data["vix_1min"],
        data["spx_5min"],
        data["spx_1min"],
    )


# ─────────────────────────────────────────────────────────────────────────────
# Parallel Backtesting
# ─────────────────────────────────────────────────────────────────────────────


def run_parallel_backtests(
    param_combos: List[Dict], data: Dict, use_gpu: bool = False
) -> List[Dict]:
    """
    Run multiple backtests in parallel.

    Args:
        param_combos: List of parameter dicts (from generate_param_combinations)
        data: Historical data (shared across all backtests)
        use_gpu: Use GPU acceleration if available

    Returns:
        List of backtest results
    """
    results = []

    # Build configs dynamically — pick up any field present in the combo dict.
    # This handles new params (max_vvix, min_term_structure_slope, etc.) automatically.
    vix_field_names = {f.name for f in fields(VixMeanRevertParams)}
    chandelier_field_names = {f.name for f in fields(ChandelierParams)}

    configs = []
    for combo in param_combos:
        vix_params = VixMeanRevertParams(
            **{k: v for k, v in combo.items() if k in vix_field_names}
        )
        chandelier_params = ChandelierParams(
            **{k: v for k, v in combo.items() if k in chandelier_field_names}
        )
        config = BacktestConfig(
            vix_params=vix_params, chandelier_params=chandelier_params, use_gpu=use_gpu
        )
        configs.append(config)

    # Run backtests — parallel on Linux/Mac, sequential on Windows to avoid
    # BrokenPipeError with multiprocessing spawn start method.
    import sys
    if sys.platform == "win32":
        total = len(configs)
        for i, cfg in enumerate(configs, 1):
            if i % 50 == 0 or i == 1:
                print(f"  Progress: {i}/{total} combinations...", flush=True)
            results.append(run_backtest_with_config(cfg, data))
    else:
        with Pool(processes=min(cpu_count(), len(configs))) as pool:
            results = pool.starmap(
                run_backtest_with_config, [(cfg, data) for cfg in configs]
            )

    return results


# ─────────────────────────────────────────────────────────────────────────────
# CLI Interface
# ─────────────────────────────────────────────────────────────────────────────


def _default_start() -> str:
    """Last 55 days — the IB hard limit for 1-min bars."""
    return (datetime.now() - timedelta(days=55)).strftime("%Y-%m-%d")


def _default_end() -> str:
    return datetime.now().strftime("%Y-%m-%d")


@click.command()
@click.option(
    "--start",
    default=_default_start(),
    help="Start date (YYYY-MM-DD). Default: today - 55 days (IB 1-min hard limit).",
)
@click.option(
    "--end",
    default=_default_end(),
    help="End date (YYYY-MM-DD). Default: today.",
)
@click.option(
    "--mode",
    type=click.Choice(["single", "grid_search"]),
    default="single",
    help="Backtest mode. Default: single",
)
@click.option(
    "--output-dir",
    type=click.Path(),
    default="./backtest_results",
    help="Output directory for results. Default: ./backtest_results",
)
@click.option(
    "--use-gpu",
    is_flag=True,
    help="Enable GPU acceleration (Polars multi-threading + CuPy if available)",
)
@click.option(
    "--num-combos",
    type=int,
    default=None,
    help="Limit grid search to N combinations (for testing). Default: all",
)
@click.option(
    "--synthetic",
    is_flag=True,
    help="Use procedurally generated VIX/SPX data (no IB Gateway required).",
)
@click.option(
    "--trimmed",
    is_flag=True,
    help="Grid search: use the trimmed 216-combo sweep instead of the full default grid.",
)
@click.option(
    "--microstructure",
    is_flag=True,
    help="Enable microstructure gate (SPX OHLCV proxy filters) during backtest.",
)
@click.option(
    "--session",
    type=click.Choice(["all", "london", "rth", "eth"]),
    default="all",
    help="Restrict entries to a session: all | london (03:00-09:15 ET) | rth (09:30-15:55 ET) | eth (non-RTH). Default: all",
)
@click.option(
    "--bb-std",
    type=float,
    default=None,
    help="Override bb_std_multiplier (e.g. 1.0, 1.5, 2.0). Default: use config default (2.0).",
)
@click.option(
    "--flatten-hh",
    type=int,
    default=None,
    help="Override flatten hour (ET). Default: 15 (3 PM).",
)
@click.option(
    "--flatten-mm",
    type=int,
    default=None,
    help="Override flatten minute (ET). Default: 50.",
)
@click.option(
    "--peak-gb",
    type=float,
    default=None,
    help="Override peak_give_back_frac (e.g. 0.30). Default: 0.55.",
)
@click.option(
    "--stop-loss",
    type=float,
    default=None,
    help="Override stop_loss_pct (e.g. -0.60). Default: -0.40.",
)
@click.option(
    "--max-vvix",
    type=float,
    default=None,
    help="Override max_vvix gate (e.g. 120). Default: 999 (off).",
)
@click.option(
    "--term-slope",
    type=float,
    default=None,
    help="Override min_term_structure_slope (e.g. -0.05). Default: -999 (off).",
)
def backtest(start: str, end: str, mode: str, output_dir: str, use_gpu: bool, num_combos: int, synthetic: bool, trimmed: bool, microstructure: bool, session: str, bb_std: float, flatten_hh: int, flatten_mm: int, peak_gb: float, stop_loss: float, max_vvix: float, term_slope: float):
    """
    Run VIX mean-reversion backtest with optional parameter optimization.

    Examples:

        # Single backtest with defaults
        python backtest_driver.py --start 2026-03-01 --end 2026-05-06

        # Grid search across parameter ranges
        python backtest_driver.py --mode grid_search --use-gpu

        # Test with limited combinations
        python backtest_driver.py --mode grid_search --num-combos 10
    """

    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)

    # Load data
    print("\n" + "=" * 80)
    print(" " * 25 + "BACKTEST DRIVER")
    print("=" * 80)
    print(f"\nRequested: {start} to {end}, mode={mode}, GPU={use_gpu}")
    print(
        f"NOTE: IB 1-min bars are capped at the last ~55 days. "
        f"The effective window will be printed after data loads."
    )

    try:
        data = asyncio.run(load_all_data(start, end, use_cache=False, use_synthetic=synthetic))
    except Exception as e:
        print(f"\n[FAIL] Failed to load data: {e}")
        return

    if not data:
        print("\n[FAIL] No data available. Check IB Gateway connection or cache.")
        return

    # ───────────────────────────────────────────────────────────────────────

    if mode == "single":
        # Single backtest
        print("\n" + "-" * 80)
        print("Running single backtest with default parameters...")
        print("-" * 80)

        config = BacktestConfig.default()
        config.use_gpu = use_gpu
        config.vix_params.session_filter = session
        if session != "all":
            print(f"[SESSION] Filter: {session.upper()}")
        if bb_std is not None:
            config.vix_params.bb_std_multiplier = bb_std
            print(f"[BB_STD]  Override: {bb_std}σ")
        if flatten_hh is not None:
            config.vix_params.flatten_hh = flatten_hh
        if flatten_mm is not None:
            config.vix_params.flatten_mm = flatten_mm
        if flatten_hh is not None or flatten_mm is not None:
            print(f"[FLATTEN] Override: {config.vix_params.flatten_hh:02d}:{config.vix_params.flatten_mm:02d} ET")
        if peak_gb is not None:
            config.vix_params.peak_give_back_frac = peak_gb
            print(f"[PEAK_GB]    Override: {peak_gb}")
        if stop_loss is not None:
            config.vix_params.stop_loss_pct = stop_loss
            print(f"[STOP_LOSS]  Override: {stop_loss}")
        if max_vvix is not None:
            config.vix_params.max_vvix = max_vvix
            print(f"[MAX_VVIX]   Override: {max_vvix}")
        if term_slope is not None:
            config.vix_params.min_term_structure_slope = term_slope
            print(f"[TERM_SLOPE] Override: {term_slope}")

        if microstructure:
            config.ms_params.enabled = True
            config.ms_params.put_min_aggressor_ratio  = 0.42
            config.ms_params.call_max_aggressor_ratio = 0.58
            config.ms_params.max_stability_score      = 0.008
            print(
                f"[MICROSTRUCTURE] Gate ENABLED  "
                f"put_min_aggr={config.ms_params.put_min_aggressor_ratio}  "
                f"call_max_aggr={config.ms_params.call_max_aggressor_ratio}  "
                f"max_stab={config.ms_params.max_stability_score}"
            )

        try:
            results = run_backtest_with_config(config, data)
        except Exception as e:
            print(f"\n[FAIL] Backtest failed: {e}")
            import traceback

            traceback.print_exc()
            return

        # Save results
        results_file = output_path / f"backtest_{datetime.now().isoformat().replace(':', '-')}.json"
        with open(results_file, "w") as f:
            json.dump(results, f, indent=2, default=str)

        print(f"\n[OK] Results saved to: {results_file}")

        # Print report
        summary_metrics = compute_summary_metrics(results)
        print_single_backtest_report(results, summary_metrics)

    # ───────────────────────────────────────────────────────────────────────

    elif mode == "grid_search":
        # Grid search
        print("\n" + "-" * 80)
        print("Running parameter grid search...")
        print("-" * 80)

        if trimmed:
            grid_ranges = TRIMMED_GRID
            print("Using TRIMMED 216-combo grid (--trimmed flag).")
        else:
            default_config = BacktestConfig.default()
            grid_ranges = default_config.grid_search_ranges
        param_combos = generate_param_combinations(grid_ranges)

        if num_combos:
            param_combos = param_combos[:num_combos]

        print(f"Testing {len(param_combos)} parameter combinations...")

        try:
            results_list = run_parallel_backtests(param_combos, data, use_gpu)
        except Exception as e:
            print(f"\n[FAIL] Grid search failed: {e}")
            import traceback

            traceback.print_exc()
            return

        # Rank results
        ranked = rank_results_by_profit_factor(results_list)

        # Save top-10
        summary_file = (
            output_path / f"grid_search_{datetime.now().isoformat().replace(':', '-')}.json"
        )
        with open(summary_file, "w") as f:
            json.dump(
                {
                    "timestamp": datetime.now().isoformat(),
                    "total_combinations": len(results_list),
                    "top_10": [
                        {
                            "rank": i + 1,
                            "score": r["score"],
                            "config": r["config"],
                            "metrics": r["metrics"],
                        }
                        for i, r in enumerate(ranked[:10])
                    ],
                },
                f,
                indent=2,
                default=str,
            )

        print(f"\n[OK] Results saved to: {summary_file}")

        # Print top-10 report
        print("\n" + "=" * 80)
        print(" " * 28 + "TOP-10 CONFIGURATIONS")
        print("=" * 80)
        print()

        for i, result in enumerate(ranked[:10], 1):
            config = result["config"]
            metrics = result["metrics"]
            summary = result["summary"]

            print(
                f"Rank #{i:2d}  |  PF: {metrics.get('profit_factor', 0):>5.2f}  "
                f"| Win: {metrics.get('win_rate_pct', 0):>6.1f}%  "
                f"| Trades: {metrics.get('total_trades', 0):>4.0f}  "
                f"| P&L: ${summary.get('total_pnl', 0):>8.2f}  "
                f"| Return: {summary.get('return_pct', 0):>6.2f}%"
            )
            vix_cfg = config.get("vix_params", {})
            print(
                f"         BB_STD={vix_cfg.get('bb_std_multiplier'):>4.2f}  "
                f"STOP={vix_cfg.get('stop_loss_pct'):>6.2f}  "
                f"PEAK_GB={vix_cfg.get('peak_give_back_frac'):>4.2f}  "
                f"MIN_PREM={vix_cfg.get('min_entry_premium', 0.0):>4.2f}"
            )
            print(
                f"         MAX_VVIX={vix_cfg.get('max_vvix', 999):>5.0f}  "
                f"TERM_SLOPE>={vix_cfg.get('min_term_structure_slope', -999):>6.2f}  "
                f"BB_PERIOD={vix_cfg.get('bb_period'):>2.0f}\n"
            )

        print("=" * 80 + "\n")


if __name__ == "__main__":
    backtest()
