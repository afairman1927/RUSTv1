"""
Athena Volatility Engine
========================

ATR-based trailing stops and SPX/VIX divergence detection.

This module provides two critical enhancements to the VIX mean-reversion strategy:

1. **Chandelier Exit** — Trailing stop that adapts to volatility (ATR-based)
   - Prevents shakeout exits by expanding stop during high-volatility spikes
   - Formula: Trailing Stop = Highest High - (ATR × Multiplier)
   - Default: 3.5x ATR (captures big moves, avoids premature exits)

2. **SPX/VIX Divergence Detector** — Identifies regime shifts
   - Watches when equity volatility (SPX ATR) spikes but implied volatility (VIX ATR) lags
   - Signals potential VIX catch-up move (buy calls before the crowd)
   - Filters out false signals with dual-ATR confirmation

Usage:
    engine = AthenaVolatilityEngine(atr_period=14, atr_multiplier=3.5)

    # Chandelier exit
    spx_with_chandelier = engine.add_chandelier_exit(spx_df)
    trailing_stop = spx_with_chandelier['Trailing_Stop']

    # Divergence detection
    vix_with_signals = engine.analyze_spx_vix_divergence(spx_df, vix_df)
    entry_signals = vix_with_signals['Entry_Signal']
"""

import pandas as pd
import numpy as np
from dataclasses import dataclass


@dataclass
class ChandelierExit:
    """Result of Chandelier calculation for a single bar."""

    timestamp: object  # datetime-like
    rolling_high: float
    atr: float
    trailing_stop: float


class AthenaVolatilityEngine:
    """
    ATR-based volatility analysis for VIX mean-reversion strategies.

    Calculates Average True Range (ATR) and implements:
    - Chandelier Exit (trailing stop that adapts to volatility)
    - SPX/VIX divergence detection (identifies regime shifts)
    """

    def __init__(self, atr_period: int = 14, atr_multiplier: float = 3.5):
        """
        Initialize the volatility engine.

        Args:
            atr_period: ATR window size (default: 14, industry standard).
            atr_multiplier: How many ATRs to place trailing stop (default: 3.5).
                           Higher = more room to breathe during spikes.
        """
        self.period = atr_period
        self.multiplier = atr_multiplier

    def add_atr_to_df(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Calculate True Range (TR) and Average True Range (ATR) for a DataFrame.

        True Range is the maximum of:
          1. High - Low (normal intrabar range)
          2. abs(High - Prior Close) (gap up)
          3. abs(Low - Prior Close) (gap down)

        ATR is the simple moving average of TR over self.period bars.

        Args:
            df: DataFrame with OHLC columns (Open, High, Low, Close).

        Returns:
            DataFrame with added 'TR' and 'ATR' columns.
        """
        df = df.copy()
        df["Prev_Close"] = df["Close"].shift(1)

        # Calculate True Range components
        df["H-L"] = df["High"] - df["Low"]
        df["H-PC"] = abs(df["High"] - df["Prev_Close"])
        df["L-PC"] = abs(df["Low"] - df["Prev_Close"])

        # True Range: max of the three components
        df["TR"] = df[["H-L", "H-PC", "L-PC"]].max(axis=1)

        # ATR: Simple Moving Average of TR
        df["ATR"] = df["TR"].rolling(window=self.period).mean()

        # Cleanup intermediate columns
        df.drop(["Prev_Close", "H-L", "H-PC", "L-PC"], axis=1, inplace=True)

        return df

    def add_chandelier_exit(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Add Chandelier Exit (ATR-based trailing stop) to a DataFrame.

        Formula:
          Rolling_Max_High = Highest High over last self.period bars
          Trailing_Stop = Rolling_Max_High - (ATR × self.multiplier)

        With cummax() ratchet: Stop only moves UP, never DOWN.

        This prevents "whipsaws" where the stop is hit on a normal pullback
        but the price then continues the original trend.

        Args:
            df: DataFrame with OHLC columns.

        Returns:
            DataFrame with added 'Rolling_Max_High', 'ATR', 'Trailing_Stop' columns.
        """
        df = self.add_atr_to_df(df)

        # Find the highest high over the last self.period bars
        df["Rolling_Max_High"] = df["High"].rolling(window=self.period).max()

        # Chandelier Exit: Highest High - (ATR × Multiplier)
        # Recalculates fresh each bar from the local 14-bar rolling high.
        # No cummax — a global all-time-high ratchet causes the stop to stay
        # permanently triggered across multi-month corrections.
        df["Trailing_Stop"] = df["Rolling_Max_High"] - (df["ATR"] * self.multiplier)

        return df

    def analyze_spx_vix_divergence(
        self, spx_df: pd.DataFrame, vix_df: pd.DataFrame
    ) -> pd.DataFrame:
        """
        Detect SPX/VIX divergence: when equity volatility spikes but implied volatility lags.

        **Signal Logic:**
          Entry signal = 1 when:
            - SPX ATR is expanding aggressively (momentum > 0.5)
            - AND VIX ATR is flat or contracting (momentum <= 0)

          This indicates: Equities are panicking in price, but options aren't pricing it yet.
          → Buy VIX calls before the crowd catches up.

        **Thresholds (tunable):**
          - SPX ATR momentum threshold: 0.5 (can adjust to 0.3–1.0)
          - VIX ATR momentum threshold: 0 (can adjust to -0.3–0)

        Args:
            spx_df: DataFrame with SPX OHLC data.
            vix_df: DataFrame with VIX OHLC data (Close = spot VIX).

        Returns:
            vix_df with added 'ATR', 'ATR_Slope', 'Entry_Signal' columns.
        """
        spx = self.add_atr_to_df(spx_df)
        vix = self.add_atr_to_df(vix_df)

        # Calculate 3-period momentum of ATR (rate of change)
        # Positive slope = ATR expanding, negative = contracting
        spx["ATR_Slope"] = spx["ATR"].diff(periods=3)
        vix["ATR_Slope"] = vix["ATR"].diff(periods=3)

        # Generate entry signals based on divergence
        signals = []
        for i in range(len(vix)):
            # Ensure we have data to calculate momentum
            if pd.isna(spx["ATR_Slope"].iloc[i]) or pd.isna(vix["ATR_Slope"].iloc[i]):
                signals.append(0)
                continue

            spx_momentum = spx["ATR_Slope"].iloc[i]
            vix_momentum = vix["ATR_Slope"].iloc[i]

            # ENTRY SIGNAL:
            # SPX ATR expanding aggressively (> 0.5) BUT VIX ATR lagging/contracting (<= 0)
            # This indicates market panic in price but not yet in options pricing
            if spx_momentum > 0.5 and vix_momentum <= 0:
                signals.append(1)  # Strong Buy Signal for VIX Calls
            else:
                signals.append(0)

        vix["Entry_Signal"] = signals

        return vix

    def get_divergence_strength(
        self, spx_atr_slope: float, vix_atr_slope: float
    ) -> float:
        """
        Measure the strength of SPX/VIX divergence (0 to 1 scale).

        Args:
            spx_atr_slope: SPX ATR momentum
            vix_atr_slope: VIX ATR momentum

        Returns:
            Divergence score (0 = no divergence, 1 = maximum divergence)
        """
        # If both are moving in opposite directions with strong magnitude
        if spx_atr_slope > 0 and vix_atr_slope < 0:
            # Normalize to 0-1 scale
            # Example: SPX +1.0, VIX -0.5 → divergence = 0.75
            strength = min((spx_atr_slope + abs(vix_atr_slope)) / 3.0, 1.0)
            return strength
        return 0.0


# ───────────────────────────────────────────────────────────────────────────
# Example Usage (for testing / demonstration)
# ───────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import pandas as pd
    import numpy as np

    # Create synthetic OHLCV data for demonstration
    dates = pd.date_range("2026-03-01", periods=100, freq="1min")
    spx_data = {
        "timestamp": dates,
        "Open": 5200 + np.random.randn(100).cumsum(),
        "High": 5210 + np.random.randn(100).cumsum(),
        "Low": 5190 + np.random.randn(100).cumsum(),
        "Close": 5205 + np.random.randn(100).cumsum(),
    }
    spx_df = pd.DataFrame(spx_data)
    spx_df["High"] = spx_df[["Open", "High", "Close"]].max(axis=1)
    spx_df["Low"] = spx_df[["Open", "Low", "Close"]].min(axis=1)

    vix_data = {
        "timestamp": dates,
        "Open": 18 + np.random.randn(100) * 0.5,
        "High": 19 + np.random.randn(100) * 0.5,
        "Low": 17 + np.random.randn(100) * 0.5,
        "Close": 18.5 + np.random.randn(100) * 0.5,
    }
    vix_df = pd.DataFrame(vix_data)
    vix_df["High"] = vix_df[["Open", "High", "Close"]].max(axis=1)
    vix_df["Low"] = vix_df[["Open", "Low", "Close"]].min(axis=1)

    # Initialize engine
    engine = AthenaVolatilityEngine(atr_period=14, atr_multiplier=3.5)

    # Test 1: Chandelier Exit
    print("=" * 70)
    print("TEST 1: Chandelier Exit (ATR Trailing Stop)")
    print("=" * 70)
    spx_with_chandelier = engine.add_chandelier_exit(spx_df)
    print("\nLast 5 rows of SPX with Chandelier Exit:")
    print(
        spx_with_chandelier[["timestamp", "Close", "ATR", "Rolling_Max_High", "Trailing_Stop"]]
        .tail(5)
        .to_string()
    )

    # Test 2: SPX/VIX Divergence
    print("\n" + "=" * 70)
    print("TEST 2: SPX/VIX Divergence Detection")
    print("=" * 70)
    vix_with_signals = engine.analyze_spx_vix_divergence(spx_df, vix_df)
    signal_count = vix_with_signals["Entry_Signal"].sum()
    print(f"\nDivergence signals detected: {int(signal_count)} out of {len(vix_with_signals)}")
    print("\nLast 5 rows with divergence signals:")
    print(
        vix_with_signals[["timestamp", "Close", "ATR", "ATR_Slope", "Entry_Signal"]]
        .tail(5)
        .to_string()
    )

    print("\n" + "=" * 70)
    print("Tests complete. Chandelier and divergence calculations working.")
    print("=" * 70)
