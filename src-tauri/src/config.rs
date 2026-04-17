/// Athena Configuration — loaded from .env and exposed to all modules.
use serde::{Deserialize, Serialize};
use std::env;

/// All tuneable parameters for the Athena execution engine.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AthenaConfig {
    // ── Broker Selection ────────────────────────────────────
    /// Which broker to use for execution: "alpaca" (default) or "ib"
    pub broker: String,
    /// When true, orders execute automatically. When false, signals log but don't trade.
    pub auto_execute: bool,

    // ── IB Connection (inactive until broker="ib") ──────────
    pub ib_host: String,
    pub ib_port: u16,
    pub ib_client_id: i32,
    pub ib_paper: bool,

    // ── Alpaca (default broker + data feed) ─────────────────
    pub alpaca_api_key: String,
    pub alpaca_secret_key: String,
    pub alpaca_data_feed: String,
    pub alpaca_paper: bool,
    pub alpaca_endpoint: String,

    // ── UDP Bridge ──────────────────────────────────────────
    pub udp_ip: String,
    pub udp_port: u16,

    // ── Spread-Scalp Entry Filters ──────────────────────────
    pub min_spread_pct: f64,
    pub max_spread_pct: f64,
    pub min_bid_size: i32,
    pub min_open_interest: i32,

    // ── Spread-Scalp Exit Strategy ──────────────────────────
    pub exit_spread_tighten_pct: f64,
    pub exit_commission_per_contract: f64,
    pub exit_min_net_profit: f64,
    pub exit_stop_loss_spread_mult: f64,
    pub exit_eod_force_close: String,
    pub exit_max_hold_minutes: i64,

    // ── Sizing ──────────────────────────────────────────────
    pub order_qty: i32,

    // ── RSI Thresholds ──────────────────────────────────────
    pub rsi_oversold: f64,
    pub rsi_overbought: f64,

    // ── Module 1: BOX Method Scanner ────────────────────────
    /// How many 1m candles to look back (4-6).
    pub box_candle_lookback: usize,
    /// Candle duration in seconds (60 = 1 minute).
    pub box_timeframe_sec: u64,
    /// Volume ratio threshold to declare a bubble (e.g., 3.0 = 3x average).
    pub volume_bubble_threshold: f64,
    /// Minimum open interest for high-OI VIX-class filtering.
    pub min_open_interest_vix: u64,
    /// Minimum gamma for entry.
    pub greeks_min_gamma: f64,
    /// Delta sweet spot floor.
    pub greeks_delta_min: f64,
    /// Delta sweet spot ceiling.
    pub greeks_delta_max: f64,

    // ── Module 2: Stealth Bidder ────────────────────────────
    /// How close to target bid before firing ($).
    pub stealth_trigger_tolerance: f64,
    /// Max wait for fill (ms).
    pub stealth_fill_timeout_ms: u64,
    /// Max simultaneous stealth entries.
    pub stealth_max_pending: usize,

    // ── Module 3: Exit Scalper Theta Tiers ──────────────────
    /// Tier 1: pure scalp window (minutes).
    pub theta_tier1_max_hold_min: i64,
    /// Tier 2: moderate hold window (minutes).
    pub theta_tier2_max_hold_min: i64,
    /// Tier 3: max hold before forced exit (minutes).
    pub theta_tier3_max_hold_min: i64,
    /// Sell when price hits this % of box high (e.g., 0.97 = 97%).
    pub exit_box_ceiling_pct: f64,

    // ── IB Paper Cash Account ───────────────────────────────
    /// IB account ID (e.g., "DQ248904").
    pub ib_account_id: String,
    /// Enforce cash-only — no margin orders.
    pub ib_cash_only: bool,

    // ── Python Paths ────────────────────────────────────────
    pub python_path: String,
    pub brain_script_path: String,
    pub screener_script_path: String,
}

impl AthenaConfig {
    /// Load configuration from environment variables with sensible defaults.
    pub fn from_env() -> Self {
        dotenv::dotenv().ok();

        Self {
            // Broker selection
            broker: env::var("ATHENA_BROKER").unwrap_or_else(|_| "alpaca".into()).to_lowercase(),
            auto_execute: env::var("ATHENA_AUTO_EXECUTE")
                .unwrap_or_else(|_| "false".into())
                .to_lowercase()
                .trim()
                .parse()
                .unwrap_or(false),

            // IB
            ib_host: env::var("IB_HOST").unwrap_or_else(|_| "127.0.0.1".into()),
            ib_port: env::var("IB_PORT")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(4002),
            ib_client_id: env::var("IB_CLIENT_ID")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(100),
            ib_paper: env::var("IB_PAPER")
                .unwrap_or_else(|_| "true".into())
                .to_lowercase()
                .trim()
                .parse()
                .unwrap_or(true),

            // Alpaca
            alpaca_api_key: env::var("ALPACA_API_KEY").unwrap_or_default(),
            alpaca_secret_key: env::var("ALPACA_SECRET_KEY").unwrap_or_default(),
            alpaca_data_feed: env::var("ALPACA_DATA_FEED").unwrap_or_else(|_| "opra".into()),
            alpaca_paper: env::var("ALPACA_PAPER")
                .unwrap_or_else(|_| "true".into())
                .to_lowercase()
                .trim()
                .parse()
                .unwrap_or(true),
            alpaca_endpoint: env::var("ALPACA_ENDPOINT")
                .unwrap_or_else(|_| "https://paper-api.alpaca.markets".into()),

            // UDP
            udp_ip: env::var("ATHENA_UDP_IP").unwrap_or_else(|_| "127.0.0.1".into()),
            udp_port: env::var("ATHENA_UDP_PORT")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(5005),

            // Entry filters
            min_spread_pct: env::var("ATHENA_MIN_SPREAD_PCT")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(0.05),
            max_spread_pct: env::var("ATHENA_MAX_SPREAD_PCT")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(0.20),
            min_bid_size: env::var("ATHENA_MIN_BID_SIZE")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(10),
            min_open_interest: env::var("MIN_OPEN_INTEREST")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(100),

            // Exit strategy
            exit_spread_tighten_pct: env::var("EXIT_SPREAD_TIGHTEN_PCT")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(0.40),
            exit_commission_per_contract: env::var("EXIT_COMMISSION_PER_CONTRACT")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(0.65),
            exit_min_net_profit: env::var("EXIT_MIN_NET_PROFIT")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(0.50),
            exit_stop_loss_spread_mult: env::var("EXIT_STOP_LOSS_SPREAD_MULT")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(2.0),
            exit_eod_force_close: env::var("EXIT_EOD_FORCE_CLOSE")
                .unwrap_or_else(|_| "15:45".into()),
            exit_max_hold_minutes: env::var("EXIT_MAX_HOLD_MINUTES")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(120),

            // Sizing
            order_qty: env::var("ATHENA_ORDER_QTY")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(1),

            // RSI
            rsi_oversold: env::var("ATHENA_RSI_OVERSOLD")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(30.0),
            rsi_overbought: env::var("ATHENA_RSI_OVERBOUGHT")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(70.0),

            // Module 1: BOX Method Scanner
            box_candle_lookback: env::var("BOX_CANDLE_LOOKBACK")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(5),
            box_timeframe_sec: env::var("BOX_TIMEFRAME_SEC")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(60),
            volume_bubble_threshold: env::var("VOLUME_BUBBLE_THRESHOLD")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(3.0),
            min_open_interest_vix: env::var("MIN_OPEN_INTEREST_VIX")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(100_000),
            greeks_min_gamma: env::var("GREEKS_MIN_GAMMA")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(0.03),
            greeks_delta_min: env::var("GREEKS_DELTA_MIN")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(0.25),
            greeks_delta_max: env::var("GREEKS_DELTA_MAX")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(0.55),

            // Module 2: Stealth Bidder
            stealth_trigger_tolerance: env::var("STEALTH_TRIGGER_TOLERANCE")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(0.02),
            stealth_fill_timeout_ms: env::var("STEALTH_FILL_TIMEOUT_MS")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(2000),
            stealth_max_pending: env::var("STEALTH_MAX_PENDING")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(5),

            // Module 3: Exit Scalper Theta Tiers
            theta_tier1_max_hold_min: env::var("THETA_TIER1_MAX_HOLD_MIN")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(15),
            theta_tier2_max_hold_min: env::var("THETA_TIER2_MAX_HOLD_MIN")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(60),
            theta_tier3_max_hold_min: env::var("THETA_TIER3_MAX_HOLD_MIN")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(120),
            exit_box_ceiling_pct: env::var("EXIT_BOX_CEILING_PCT")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(0.97),

            // IB Paper Cash Account
            ib_account_id: env::var("IB_ACCOUNT_ID").unwrap_or_else(|_| "DQ248904".into()),
            ib_cash_only: env::var("IB_CASH_ONLY")
                .unwrap_or_else(|_| "true".into())
                .to_lowercase()
                .trim()
                .parse()
                .unwrap_or(true),

            // Python
            python_path: env::var("PYTHON_PATH").unwrap_or_else(|_| "python".into()),
            brain_script_path: env::var("ATHENA_BRAIN_SCRIPT").unwrap_or_else(|_| {
                "athena_protocol/brain/live_alpaca_engine.py".into()
            }),
            screener_script_path: env::var("ATHENA_SCREENER_SCRIPT").unwrap_or_else(|_| {
                "athena_protocol/brain/sector_volatility_screener.py".into()
            }),
        }
    }

    /// Parse the EOD force-close time to (hour, minute).
    pub fn eod_force_close_time(&self) -> (u32, u32) {
        let parts: Vec<&str> = self.exit_eod_force_close.split(':').collect();
        let hour = parts.first().and_then(|v| v.parse().ok()).unwrap_or(15);
        let minute = parts.get(1).and_then(|v| v.parse().ok()).unwrap_or(45);
        (hour, minute)
    }

    /// Whether we're using Alpaca as the broker.
    pub fn is_alpaca(&self) -> bool {
        self.broker == "alpaca"
    }

    /// Whether we're using IB as the broker.
    pub fn is_ib(&self) -> bool {
        self.broker == "ib"
    }
}
