"""
Backtest Configuration Classes
=============================

Defines all tunable parameters for VIX mean-reversion strategy backtesting.
Replicates exact settings from vix_mean_revert_brain.py.

Parameters are organized by category:
  - VixMeanRevertParams: Bollinger band + exit tick logic
  - ChandelierParams: ATR-based trailing stop
  - BacktestConfig: Master configuration + grid search setup
"""

from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional
from datetime import datetime, timedelta

from microstructure_engine import MicrostructureParams

# IB hard limit: 1-min bars are purged after ~55 days — this is the safe window.
IB_1MIN_WINDOW_DAYS = 55


@dataclass
class VixMeanRevertParams:
    """
    Core VIX mean-reversion strategy parameters.
    All settings replicate vix_mean_revert_brain.py configuration constants.
    """

    # ─── Bollinger Band Configuration ───────────────────────────────────
    bb_period: int = 20
    """Rolling window for mean + stdev calculation (samples). Default: 20."""

    bb_std_multiplier: float = 2.0
    """Band width: mean ± (stdev × this). Default: 2.0σ."""

    exit_band_tol: float = 1.0
    """Exit zone tolerance inward from mean. Default: 1.0σ.
    EXIT when VIX is within (mean ± exit_band_tol × stdev)."""

    # ─── Entry / Exit Logic ────────────────────────────────────────────
    strike_offset: int = 0
    """OTM strike offset. 0=ATM (rounded to VX_front), +N=N strikes OTM."""

    stop_loss_pct: float = -0.40
    """Exit if premium decays by this fraction. Default: -40%."""

    min_entry_premium: float = 0.0
    """Skip entry if Black-Scholes premium is below this threshold (per share).
    Filters out near-worthless OTM options that have extreme gamma noise.
    Example: 0.10 skips options priced below $10/contract. Default: 0.0 (no filter)."""

    max_vvix: float = 999.0
    """Block entry if VVIX (vol-of-VIX) exceeds this. High VVIX = explosive regime where
    mean-reversion thesis breaks down. Real VVIX is 80-130; use 100-120 to filter crises.
    Default: 999.0 (no filter)."""

    min_term_structure_slope: float = -999.0
    """Block entry if (VIX3M - VIX) / VIX is below this. Negative = backwardation = crisis.
    0.0 requires contango (VIX3M > VIX) before entering.
    -0.05 allows mild backwardation but blocks deep crisis. Default: -999.0 (no filter)."""

    peak_give_back_frac: float = 0.55
    """Profit protection: exit if pnl < peak × (1 - this). Default: 0.55.
    Example: if peak +1.00, exit at 1.00 × (1 - 0.55) = +0.45 (gave back 55%)."""

    cooldown_sec: int = 180
    """Minimum seconds between successive entry signals. Default: 180 (3 min)."""

    max_concurrent_positions: int = 1
    """Maximum open positions at any time (cash account constraint). Default: 1."""

    position_contracts: int = 1
    """Contracts per entry. Default: 1 (100 options = 1 contract)."""

    # ─── Extended Hours Settings ────────────────────────────────────────
    rth_only: bool = False
    """Restrict trading to RTH (9:30-16:00 ET) only. Default: False (24/5 extended hours)."""

    session_filter: str = "all"
    """Restrict entries to a specific trading session (ET):
      'all'    — no restriction (default)
      'london' — 03:00–09:15 (London RTH overlapping VIX pre-market)
      'rth'    — 09:30–15:55 (US regular trading hours)
      'eth'    — everything outside RTH (overnight + London)
    """

    flatten_hh: int = 15
    """Hour to force-close all positions (ET). Default: 15 (3:50 PM)."""

    flatten_mm: int = 50
    """Minute to force-close. Combined: 3:50 PM ET — 10 min before RTH close."""

    # ─── Time-of-Day Exit Tick Requirements ─────────────────────────────
    # (from vix_mean_revert_brain.py lines 121–128)
    revert_ticks_open: int = 1
    """Ticks inside exit zone required to confirm mean reversion: 9:30-9:35 zone."""

    revert_ticks_eleven: int = 5
    """Ticks inside exit zone required: 10:45-11:30 zone (11am spike window)."""

    revert_ticks_midday: int = 4
    """Ticks inside exit zone required: 11:30-14:00 zone (midday contractions)."""

    revert_ticks_default: int = 3
    """Ticks inside exit zone required: all other times (default)."""

    # ─── Timing Windows ────────────────────────────────────────────────
    open_explosive_end_hh: int = 9
    open_explosive_end_mm: int = 35
    """End of 9:30-9:35 explosive open zone."""

    eleven_spike_start_hh: int = 10
    eleven_spike_start_mm: int = 45
    """Start of 10:45-11:30 spike window."""

    eleven_spike_end_hh: int = 11
    eleven_spike_end_mm: int = 30
    """End of spike window."""

    midday_end_hh: int = 14
    midday_end_mm: int = 0
    """End of midday zone (14:00 = 2 PM ET)."""

    # ─── Mean-Revert Grace Window ──────────────────────────────────────
    mean_revert_grace_bars: int = 3
    """When inside_box_ticks > 0 (mean-revert building), suppress Gate D
    (peak giveback) and Gate E (chandelier) for this many 1-min bars.
    Gate C (stop-loss) always fires. Set 0 to disable grace window."""

    # ─── Signal Cadence ────────────────────────────────────────────────
    vix_buffer_len: int = 60
    """Max rolling buffer size (samples). ~30 min @ 30s refresh."""

    signal_loop_sec: int = 5
    """Entry/exit decision frequency (seconds)."""


@dataclass
class ChandelierParams:
    """
    ATR-based trailing stop (Chandelier Exit) parameters.
    From AthenaVolatilityEngine class.
    """

    use_chandelier: bool = True
    """Enable/disable Chandelier trailing stop logic."""

    atr_period: int = 14
    """Standard ATR window (industry default). Default: 14."""

    atr_multiplier: float = 3.5
    """How much room to give: Trailing Stop = Highest High - (ATR × this).
    Higher = more tolerance for pullbacks.
    Default: 3.5x (captures big moves, avoids shakeout exits)."""

    dual_atr_enabled: bool = False
    """Monitor SPX ATR vs. VIX ATR divergence for entry signal.
    Default: False (reserved for future enhancement)."""


@dataclass
class BacktestConfig:
    """
    Master configuration for backtest driver.
    Combines all strategy parameters + backtest infrastructure settings.
    """

    # ─── Strategy Parameters ───────────────────────────────────────────
    vix_params: VixMeanRevertParams = field(default_factory=VixMeanRevertParams)
    """Core VIX mean-reversion parameters."""

    chandelier_params: ChandelierParams = field(default_factory=ChandelierParams)
    """ATR-based trailing stop parameters."""

    ms_params: MicrostructureParams = field(default_factory=MicrostructureParams)
    """Microstructure entry filters (proxy in backtest, real L2 in live).
    Disabled by default — enable after calibrating proxy vs. real thresholds."""

    # ─── Data & Backtest Settings ──────────────────────────────────────
    # Defaults to the last 55 days — the hard limit of what IB returns for
    # 1-min bars. Using a wider window causes entries with no 1-min exit data,
    # which produces completely fabricated P&L. Do not widen beyond 55 days
    # unless you have a local Parquet archive built by --append.
    data_start_date: str = field(
        default_factory=lambda: (datetime.now() - timedelta(days=IB_1MIN_WINDOW_DAYS)).strftime("%Y-%m-%d")
    )
    """Start date for historical data (YYYY-MM-DD). Defaults to today - 55 days."""

    data_end_date: str = field(
        default_factory=lambda: datetime.now().strftime("%Y-%m-%d")
    )
    """End date for historical data (YYYY-MM-DD). Defaults to today."""

    starting_cash: float = 10000.0
    """Paper trading account size. Default: $10,000."""

    commission_per_contract: float = 1.00
    """Commission per 1 contract (100 options). Default: $1.00."""

    # ─── Output & Reporting ────────────────────────────────────────────
    output_dir: Path = field(default_factory=lambda: Path("./backtest_results"))
    """Directory to save backtest JSON results."""

    # ─── Grid Search Settings ──────────────────────────────────────────
    enable_grid_search: bool = False
    """Enable parameter sweep (vs. single backtest)."""

    grid_search_ranges: dict = field(
        default_factory=lambda: {
            "bb_period": [15, 20, 25],
            "bb_std_multiplier": [1.5, 2.0, 2.5],
            "exit_band_tol": [0.5, 1.0, 1.5],
            "stop_loss_pct": [-0.20, -0.40, -0.60],
            "peak_give_back_frac": [0.30, 0.55, 0.70],
            "revert_ticks_default": [2, 3, 4],
            "atr_multiplier": [2.0, 3.5, 5.0],
            "mean_revert_grace_bars": [0, 1, 3, 5],
            "min_entry_premium": [0.0, 0.05, 0.10],
            "max_vvix": [100, 120],
            "min_term_structure_slope": [-0.05, 0.0],
        }
    )
    """Parameter ranges for grid search. Only used if enable_grid_search=True."""

    use_gpu: bool = False
    """Enable GPU acceleration (Polars + optional CuPy). Default: False."""

    # ─── Metadata ──────────────────────────────────────────────────────
    description: str = "VIX mean-reversion backtest"
    """Human-readable description of this backtest config."""

    @classmethod
    def default(cls) -> "BacktestConfig":
        """Create a default backtest configuration."""
        return cls()

    @classmethod
    def from_dict(cls, d: dict) -> "BacktestConfig":
        """Instantiate from dictionary (e.g., loaded from JSON)."""
        vix_params = VixMeanRevertParams(**d.pop("vix_params", {}))
        chandelier_params = ChandelierParams(**d.pop("chandelier_params", {}))
        ms_params = MicrostructureParams(**d.pop("ms_params", {}))

        if "output_dir" in d and isinstance(d["output_dir"], str):
            d["output_dir"] = Path(d["output_dir"])

        return cls(vix_params=vix_params, chandelier_params=chandelier_params, ms_params=ms_params, **d)

    def to_dict(self) -> dict:
        """Convert to dictionary (JSON-serializable)."""
        return {
            "vix_params": asdict(self.vix_params),
            "chandelier_params": asdict(self.chandelier_params),
            "ms_params": asdict(self.ms_params),
            "data_start_date": self.data_start_date,
            "data_end_date": self.data_end_date,
            "starting_cash": self.starting_cash,
            "commission_per_contract": self.commission_per_contract,
            "output_dir": str(self.output_dir),
            "enable_grid_search": self.enable_grid_search,
            "grid_search_ranges": self.grid_search_ranges,
            "use_gpu": self.use_gpu,
            "description": self.description,
        }

    def get_revert_ticks(self, hour: int, minute: int) -> int:
        """
        Get required ticks inside exit zone for given time-of-day.
        Replicates vix_mean_revert_brain.py lines 121–128.
        """
        if hour == 9 and minute < 35:
            return self.vix_params.revert_ticks_open
        elif 10 <= hour < 11 and (hour > 10 or minute >= 45):
            # 10:45–11:30
            return self.vix_params.revert_ticks_eleven
        elif 11 <= hour < 14:
            # 11:30–14:00
            return self.vix_params.revert_ticks_midday
        else:
            return self.vix_params.revert_ticks_default


@dataclass
class GridSearchRange:
    """Represents one parameter in a grid search sweep."""

    param_name: str
    """E.g., 'bb_period', 'atr_multiplier'."""

    values: list
    """List of values to test. E.g., [15, 20, 25]."""


def generate_param_combinations(grid_search_ranges: dict) -> list[dict]:
    """
    Generate all parameter combinations from grid_search_ranges.

    Args:
        grid_search_ranges: dict like {"bb_period": [15, 20, 25], "atr_multiplier": [2.0, 3.5, 5.0]}

    Returns:
        list of dicts, each representing one parameter combination.
        Example: [{"bb_period": 15, "atr_multiplier": 2.0}, {"bb_period": 15, "atr_multiplier": 3.5}, ...]
    """
    from itertools import product

    keys = list(grid_search_ranges.keys())
    values = [grid_search_ranges[k] for k in keys]

    combos = []
    for combo_values in product(*values):
        combo_dict = dict(zip(keys, combo_values))
        combos.append(combo_dict)

    return combos


if __name__ == "__main__":
    # Example: Create and display default config
    config = BacktestConfig.default()
    print("Default Backtest Configuration:")
    print("=" * 70)
    import json

    print(json.dumps(config.to_dict(), indent=2, default=str))

    # Example: Grid search combinations
    print("\n\nGrid Search Example (first 5 combinations):")
    print("=" * 70)
    combos = generate_param_combinations(config.grid_search_ranges)
    for i, combo in enumerate(combos[:5]):
        print(f"Combo {i}: {combo}")
    print(f"... ({len(combos)} total combinations)")
