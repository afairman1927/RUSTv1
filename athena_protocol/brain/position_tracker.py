"""
Position Tracker
================

Manages the lifecycle of VIX options trades: entry, exit, P&L calculation.
Maintains a portfolio state (open positions, closed trades, cash).

Core classes:
  - VixTrade: Complete record of one entry-to-exit cycle
  - PortfolioSnapshot: Current state of portfolio (positions, equity)
  - PositionTracker: Manages entries, exits, and portfolio bookkeeping
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, List
from enum import Enum


class ExitReason(str, Enum):
    """Enumeration of reasons a position was closed."""

    MEAN_REVERT = "mean_revert"
    """VIX returned to mean (confirmed inside_box_ticks)."""

    STOP_LOSS = "stop_loss"
    """Premium decayed beyond stop_loss_pct threshold."""

    PEAK_GIVEBACK = "peak_giveback"
    """Peak profit protection: pnl < peak × (1 - peak_give_back_frac)."""

    CHANDELIER = "chandelier"
    """ATR-based trailing stop triggered."""

    EOD = "eod"
    """End-of-day flatten (9:13 AM ET) for OTM positions."""

    EOD_ITM = "eod_itm"
    """End-of-day hold ITM positions to expiration."""

    COOLDOWN = "cooldown"
    """Forced exit due to minimum cooldown period not elapsed."""

    BACKTEST_END = "backtest_end"
    """Position closed at end of backtest data."""


@dataclass
class VixTrade:
    """
    Complete record of one VIX options trade from entry to exit.

    Captures entry/exit signal, premiums, P&L, and hold duration.
    Used for trade log and performance analysis.
    """

    # ─── Entry Information ─────────────────────────────────────────────
    side: str
    """'PUT' or 'CALL'."""

    strike: float
    """Strike price (relative to VX_front)."""

    expiry: str
    """Expiration date (YYYYMMDD). E.g., '20260501'."""

    entry_time: datetime
    """When the entry signal fired."""

    entry_vix: float
    """Spot VIX at entry."""

    entry_zscore: float
    """Z-score of VIX at entry (how many σ from mean)."""

    entry_premium: float
    """Black-Scholes estimate: what we would pay to enter."""

    entry_reason: str
    """Entry signal reason: 'above_upper' or 'below_lower'."""

    # ─── Exit Information ──────────────────────────────────────────────
    exit_time: Optional[datetime] = None
    """When the position closed."""

    exit_vix: Optional[float] = None
    """Spot VIX at exit."""

    exit_premium: Optional[float] = None
    """Black-Scholes estimate: what we would receive to exit."""

    exit_reason: Optional[str] = None
    """Reason for exit: from ExitReason enum."""

    # ─── Position Tracking ────────────────────────────────────────────
    quantity: int = 1
    """Number of contracts (typically 1 for paper trading)."""

    # ─── Peak Tracking (for peak_give_back logic) ──────────────────────
    peak_pnl: float = 0.0
    """Highest P&L (in dollars) seen during the position."""

    peak_vix: Optional[float] = None
    """VIX level when peak P&L was reached."""

    # ─── Mean Reversion Tick Counter ──────────────────────────────────
    inside_box_ticks: int = 0
    """Running count of consecutive 1-min bars where VIX is inside the exit band.
    Reset to 0 when VIX leaves the band. Used by the confirmed-reversion exit gate."""

    # ─── Derived Properties (Computed on Demand) ───────────────────────

    @property
    def is_closed(self) -> bool:
        """Whether this trade has exited."""
        return self.exit_time is not None

    @property
    def hold_duration(self) -> Optional[float]:
        """Hold time in seconds. None if not yet closed."""
        if not self.is_closed:
            return None
        return (self.exit_time - self.entry_time).total_seconds()

    @property
    def hold_minutes(self) -> Optional[float]:
        """Hold time in minutes."""
        if self.hold_duration is None:
            return None
        return self.hold_duration / 60.0

    @property
    def vix_move(self) -> Optional[float]:
        """Move in VIX from entry to exit (exit_vix - entry_vix). None if not closed."""
        if self.exit_vix is None:
            return None
        return self.exit_vix - self.entry_vix

    @property
    def gross_premium_pnl(self) -> Optional[float]:
        """
        Gross profit/loss on premium (before commission).
        For options: (exit_premium - entry_premium) × 100 × quantity.
        Example: bought call at 0.46, sold at 0.56 = +0.10 × 100 = +$10 per contract.
        """
        if self.exit_premium is None:
            return None
        return (self.exit_premium - self.entry_premium) * 100 * self.quantity

    @property
    def premium_pnl_pct(self) -> Optional[float]:
        """
        Percentage P&L on premium.
        Example: entry 0.46, exit 0.56 = +21.74%.
        """
        if self.entry_premium <= 0 or self.exit_premium is None:
            return None
        return ((self.exit_premium - self.entry_premium) / self.entry_premium) * 100

    @property
    def is_winner(self) -> Optional[bool]:
        """Whether the trade was profitable."""
        if self.gross_premium_pnl is None:
            return None
        return self.gross_premium_pnl > 0

    def __repr__(self) -> str:
        """Pretty string representation for logging."""
        status = "CLOSED" if self.is_closed else "OPEN"
        pnl_str = f"${self.gross_premium_pnl:+.2f}" if self.is_closed else "?"
        return (
            f"VixTrade({status} {self.side:4s} "
            f"{self.entry_time.strftime('%H:%M:%S')} "
            f"VIX={self.entry_vix:5.1f} "
            f"K={self.strike:6.1f} "
            f"{pnl_str} "
            f"reason={self.exit_reason or 'pending'})"
        )


@dataclass
class PortfolioSnapshot:
    """
    Snapshot of portfolio state at a given timestamp.
    Includes open positions, closed trades, cash, and derived metrics.
    """

    timestamp: datetime
    """When this snapshot was taken."""

    cash: float
    """Available cash (starting_cash + realized_pnl - margin)."""

    open_positions: List[VixTrade] = field(default_factory=list)
    """Currently active positions."""

    closed_trades: List[VixTrade] = field(default_factory=list)
    """Completed trades with entry and exit."""

    # ─── Derived Metrics ───────────────────────────────────────────────

    @property
    def unrealized_pnl(self) -> float:
        """Sum of P&L on open positions (theoretical, assuming mark-to-market)."""
        # For open positions, estimate exit at current premium (not available here)
        # For now, return 0 (will be computed in backtest engine)
        return 0.0

    @property
    def realized_pnl(self) -> float:
        """Sum of P&L on closed trades."""
        return sum(t.gross_premium_pnl for t in self.closed_trades if t.is_closed)

    @property
    def total_pnl(self) -> float:
        """Realized + unrealized P&L."""
        return self.realized_pnl + self.unrealized_pnl

    @property
    def equity(self) -> float:
        """Total account equity: cash + total P&L."""
        return self.cash + self.total_pnl

    @property
    def num_open_positions(self) -> int:
        """Count of open trades."""
        return len(self.open_positions)

    @property
    def num_closed_trades(self) -> int:
        """Count of completed trades."""
        return len(self.closed_trades)

    @property
    def win_rate(self) -> Optional[float]:
        """Percentage of closed trades that were winners."""
        if self.num_closed_trades == 0:
            return None
        wins = sum(1 for t in self.closed_trades if t.is_winner)
        return (wins / self.num_closed_trades) * 100

    @property
    def avg_winner(self) -> Optional[float]:
        """Average P&L of winning trades."""
        winners = [t.gross_premium_pnl for t in self.closed_trades if t.is_winner]
        if not winners:
            return None
        return sum(winners) / len(winners)

    @property
    def avg_loser(self) -> Optional[float]:
        """Average P&L of losing trades."""
        losers = [t.gross_premium_pnl for t in self.closed_trades if not t.is_winner]
        if not losers:
            return None
        return sum(losers) / len(losers)

    @property
    def profit_factor(self) -> Optional[float]:
        """Ratio of gross wins to gross losses (capped to avoid division by zero)."""
        if self.num_closed_trades == 0:
            return None
        total_wins = sum(t.gross_premium_pnl for t in self.closed_trades if t.is_winner)
        total_losses = abs(
            sum(t.gross_premium_pnl for t in self.closed_trades if not t.is_winner)
        )
        if total_losses <= 0:
            return 1.0 if total_wins > 0 else 0.0
        return total_wins / total_losses


class PositionTracker:
    """
    Manages the lifecycle of VIX options trades.

    Responsibilities:
      - Open new positions (store entry details)
      - Close positions (record exit, calculate P&L)
      - Track cash balance after commissions
      - Generate portfolio snapshots
      - Maintain trade history
    """

    def __init__(self, starting_cash: float, commission_per_contract: float = 1.00):
        """
        Initialize the tracker.

        Args:
            starting_cash: Initial account balance.
            commission_per_contract: Commission per 1 contract (round-trip = 2x).
        """
        self.starting_cash = starting_cash
        self.commission_per_contract = commission_per_contract
        self.cash = starting_cash

        self.open_positions: List[VixTrade] = []
        self.closed_trades: List[VixTrade] = []

    def enter(
        self,
        side: str,
        strike: float,
        expiry: str,
        entry_time: datetime,
        entry_vix: float,
        entry_zscore: float,
        entry_premium: float,
        reason: str,
    ) -> VixTrade:
        """
        Create and open a new position.

        Args:
            side: 'PUT' or 'CALL'.
            strike: Strike price.
            expiry: Expiration (YYYYMMDD).
            entry_time: When entry fired.
            entry_vix: Spot VIX at entry.
            entry_zscore: Z-score at entry.
            entry_premium: Black-Scholes premium estimate.
            reason: Entry signal reason ('above_upper' or 'below_lower').

        Returns:
            The newly created VixTrade object.
        """
        trade = VixTrade(
            side=side,
            strike=strike,
            expiry=expiry,
            entry_time=entry_time,
            entry_vix=entry_vix,
            entry_zscore=entry_zscore,
            entry_premium=entry_premium,
            entry_reason=reason,
        )
        self.open_positions.append(trade)
        return trade

    def exit(
        self,
        position_idx: int,
        exit_time: datetime,
        exit_vix: float,
        exit_premium: float,
        reason: str,
    ) -> VixTrade:
        """
        Close an open position and record the exit.

        Args:
            position_idx: Index in self.open_positions.
            exit_time: When exit fired.
            exit_vix: Spot VIX at exit.
            exit_premium: Black-Scholes premium at exit.
            reason: Exit reason (from ExitReason enum or string).

        Returns:
            The closed VixTrade with updated exit details.

        Raises:
            IndexError: If position_idx is out of range.
        """
        if position_idx < 0 or position_idx >= len(self.open_positions):
            raise IndexError(
                f"Position index {position_idx} out of range "
                f"(have {len(self.open_positions)} open positions)"
            )

        trade = self.open_positions.pop(position_idx)
        trade.exit_time = exit_time
        trade.exit_vix = exit_vix
        trade.exit_premium = exit_premium
        trade.exit_reason = reason

        # Update cash: add profit/loss minus round-trip commission
        if trade.gross_premium_pnl is not None:
            round_trip_commission = self.commission_per_contract * 2 * trade.quantity
            net_pnl = trade.gross_premium_pnl - round_trip_commission
            self.cash += net_pnl

        self.closed_trades.append(trade)
        return trade

    def update_peak_pnl(self, position_idx: int, current_vix: float, mark_premium: float):
        """
        Update peak P&L tracking for an open position (called each tick).

        Args:
            position_idx: Index of position in self.open_positions.
            current_vix: Current spot VIX.
            mark_premium: Current mark-to-market premium (not entry, but current).
        """
        if position_idx < 0 or position_idx >= len(self.open_positions):
            return

        trade = self.open_positions[position_idx]
        current_pnl = (mark_premium - trade.entry_premium) * 100 * trade.quantity

        if current_pnl > trade.peak_pnl:
            trade.peak_pnl = current_pnl
            trade.peak_vix = current_vix

    def snapshot(self, timestamp: datetime) -> PortfolioSnapshot:
        """
        Generate a portfolio snapshot at the current moment.

        Args:
            timestamp: Timestamp of snapshot.

        Returns:
            PortfolioSnapshot with current state and metrics.
        """
        return PortfolioSnapshot(
            timestamp=timestamp,
            cash=self.cash,
            open_positions=list(self.open_positions),
            closed_trades=list(self.closed_trades),
        )

    def summary(self) -> dict:
        """
        Generate a summary report of all closed trades.

        Returns:
            Dictionary with statistics: total trades, win rate, P&L, etc.
        """
        if not self.closed_trades:
            return {
                "total_trades": 0,
                "win_rate": None,
                "total_pnl": 0.0,
                "final_equity": self.cash,
                "avg_trade_pnl": None,
                "max_win": None,
                "max_loss": None,
                "profit_factor": None,
                "avg_hold_seconds": None,
            }

        total_pnl = sum(t.gross_premium_pnl for t in self.closed_trades)
        winners = [t for t in self.closed_trades if t.is_winner]
        losers = [t for t in self.closed_trades if not t.is_winner]
        holds = [t.hold_duration for t in self.closed_trades if t.hold_duration]

        win_rate = (len(winners) / len(self.closed_trades)) * 100
        avg_winner = sum(t.gross_premium_pnl for t in winners) / len(winners) if winners else 0
        avg_loser = (
            sum(t.gross_premium_pnl for t in losers) / len(losers) if losers else 0
        )

        # Profit factor
        if avg_loser < 0:
            pf = avg_winner / abs(avg_loser)
        else:
            pf = 1.0 if avg_winner > 0 else 0.0

        return {
            "total_trades": len(self.closed_trades),
            "win_rate_pct": win_rate,
            "total_pnl": total_pnl,
            "final_equity": self.cash,
            "avg_trade_pnl": total_pnl / len(self.closed_trades),
            "max_win": max((t.gross_premium_pnl for t in winners), default=0),
            "max_loss": min((t.gross_premium_pnl for t in losers), default=0),
            "profit_factor": pf,
            "avg_hold_seconds": sum(holds) / len(holds) if holds else None,
        }


if __name__ == "__main__":
    # Example: Create trades and track positions
    from datetime import timedelta

    tracker = PositionTracker(starting_cash=10000.0, commission_per_contract=1.00)

    # Simulate an entry at 10:50 AM
    entry_time = datetime(2026, 3, 4, 10, 50, 0)
    trade1 = tracker.enter(
        side="PUT",
        strike=22.0,
        expiry="20260306",
        entry_time=entry_time,
        entry_vix=22.5,
        entry_zscore=2.1,
        entry_premium=0.46,
        reason="above_upper",
    )

    print(f"Opened: {trade1}")
    print(f"Cash after entry: ${tracker.cash:,.2f}\n")

    # Update peak P&L after a few ticks
    tracker.update_peak_pnl(0, current_vix=23.0, mark_premium=0.65)
    tracker.update_peak_pnl(0, current_vix=22.8, mark_premium=0.70)

    # Simulate an exit 5 minutes later
    exit_time = entry_time + timedelta(minutes=5)
    trade1 = tracker.exit(
        position_idx=0,
        exit_time=exit_time,
        exit_vix=20.2,
        exit_premium=0.56,
        reason="mean_revert",
    )

    print(f"Closed: {trade1}")
    print(f"P&L: {trade1.gross_premium_pnl:+.2f} (before commission)")
    print(f"Hold time: {trade1.hold_minutes:.1f} minutes")
    print(f"Cash after exit: ${tracker.cash:,.2f}\n")

    # Generate summary
    summary = tracker.summary()
    print("Summary Report:")
    for key, val in summary.items():
        if isinstance(val, float):
            print(f"  {key:.<30s} {val:>10.2f}")
        else:
            print(f"  {key:.<30s} {val:>10}")
