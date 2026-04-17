/// Position tracking for open options trades.
/// Each position tracks entry conditions, commission costs, and P&L.
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use uuid::Uuid;

/// The lifecycle state of a position.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub enum PositionStatus {
    /// Order submitted to IB, awaiting fill confirmation.
    PendingEntry,
    /// Filled and actively monitored by the exit engine.
    Open,
    /// Exit order submitted, awaiting fill confirmation.
    PendingExit,
    /// Fully closed.
    Closed,
}

/// Reason why the exit engine decided to close this position.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub enum ExitReason {
    SpreadTightened,
    ProfitTarget,
    StopLoss,
    SpreadBlowout,
    EodForceClose,
    MaxHoldTime,
    ManualClose,
}

/// A single open (or recently closed) options position.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OpenPosition {
    /// Unique ID for this position.
    pub id: String,
    /// The OPRA / OCC symbol (e.g. "TQQQ260417C00050000").
    pub symbol: String,
    /// Underlying ticker (e.g. "TQQQ").
    pub underlying: String,
    /// "C" or "P".
    pub option_type: String,
    /// Source that generated this signal.
    pub signal_source: String,
    /// Number of contracts.
    pub qty: i32,
    /// Price we paid (per-share, at bid side of wide spread).
    pub entry_price: f64,
    /// Bid-ask spread width at entry time.
    pub entry_spread: f64,
    /// Bid price at entry.
    pub entry_bid: f64,
    /// Ask price at entry.
    pub entry_ask: f64,
    /// When we entered.
    pub entry_time: DateTime<Utc>,
    /// IB order ID for the entry.
    pub entry_order_id: Option<i32>,
    /// Commission per contract ($0.65 for IB).
    pub commission_per_contract: f64,

    // ── Live state (updated by exit engine) ─────────────────
    /// Current bid.
    pub current_bid: f64,
    /// Current ask.
    pub current_ask: f64,
    /// Current spread width.
    pub current_spread: f64,
    /// Last quote update time.
    pub last_quote_time: DateTime<Utc>,

    // ── Exit state ──────────────────────────────────────────
    /// Lifecycle state.
    pub status: PositionStatus,
    /// Exit price (filled price when closed).
    pub exit_price: Option<f64>,
    /// Exit time.
    pub exit_time: Option<DateTime<Utc>>,
    /// Why we exited.
    pub exit_reason: Option<ExitReason>,
    /// IB order ID for the exit.
    pub exit_order_id: Option<i32>,
}

impl OpenPosition {
    /// Create a new position from a received signal.
    pub fn new(
        symbol: String,
        underlying: String,
        option_type: String,
        signal_source: String,
        qty: i32,
        entry_price: f64,
        entry_bid: f64,
        entry_ask: f64,
        commission_per_contract: f64,
    ) -> Self {
        let entry_spread = entry_ask - entry_bid;
        Self {
            id: Uuid::new_v4().to_string(),
            symbol,
            underlying,
            option_type,
            signal_source,
            qty,
            entry_price,
            entry_spread,
            entry_bid,
            entry_ask,
            entry_time: Utc::now(),
            entry_order_id: None,
            commission_per_contract,
            current_bid: entry_bid,
            current_ask: entry_ask,
            current_spread: entry_spread,
            last_quote_time: Utc::now(),
            status: PositionStatus::PendingEntry,
            exit_price: None,
            exit_time: None,
            exit_reason: None,
            exit_order_id: None,
        }
    }

    /// Update with a fresh quote from IB or the data feed.
    pub fn update_quote(&mut self, bid: f64, ask: f64) {
        if bid > 0.0 && ask > 0.0 && ask >= bid {
            self.current_bid = bid;
            self.current_ask = ask;
            self.current_spread = ask - bid;
            self.last_quote_time = Utc::now();
        }
    }

    /// The price we need to sell at (per share) to break even after round-trip commissions.
    pub fn breakeven_sell_price(&self) -> f64 {
        let round_trip_commission = 2.0 * self.commission_per_contract;
        let commission_per_share = round_trip_commission / 100.0; // 1 contract = 100 shares
        self.entry_price + commission_per_share
    }

    /// Gross P&L in dollars (before commissions).
    pub fn gross_pnl(&self) -> f64 {
        let exit_or_current = self.exit_price.unwrap_or(self.current_bid);
        (exit_or_current - self.entry_price) * 100.0 * self.qty as f64
    }

    /// Total commission cost for round-trip.
    pub fn total_commission(&self) -> f64 {
        2.0 * self.commission_per_contract * self.qty as f64
    }

    /// Net P&L in dollars (after commissions).
    pub fn net_pnl(&self) -> f64 {
        self.gross_pnl() - self.total_commission()
    }

    /// Net P&L as a percentage of capital deployed.
    pub fn net_pnl_pct(&self) -> f64 {
        let capital = self.entry_price * 100.0 * self.qty as f64;
        if capital <= 0.0 {
            return 0.0;
        }
        (self.net_pnl() / capital) * 100.0
    }

    /// How many minutes this position has been held.
    pub fn hold_minutes(&self) -> i64 {
        let end = self.exit_time.unwrap_or_else(Utc::now);
        (end - self.entry_time).num_minutes()
    }

    /// How much the spread has narrowed relative to entry (0.0 = same, 1.0 = fully closed).
    pub fn spread_compression_ratio(&self) -> f64 {
        if self.entry_spread <= 0.0 {
            return 0.0;
        }
        1.0 - (self.current_spread / self.entry_spread).min(1.0).max(0.0)
    }

    /// Mark this position as closed.
    pub fn close(&mut self, exit_price: f64, reason: ExitReason) {
        self.exit_price = Some(exit_price);
        self.exit_time = Some(Utc::now());
        self.exit_reason = Some(reason);
        self.status = PositionStatus::Closed;
    }
}

/// Summary of all positions for the UI.
#[derive(Debug, Serialize, Deserialize)]
pub struct PositionSummary {
    pub total_open: usize,
    pub total_closed: usize,
    pub total_net_pnl: f64,
    pub total_commission: f64,
    pub total_gross_pnl: f64,
    pub positions: Vec<OpenPosition>,
}
