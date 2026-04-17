/// Spread-scalp exit strategy engine.
///
/// Core logic:
/// 1. Buy at the BID side of a WIDE spread (entry)
/// 2. Monitor the spread width continuously
/// 3. When spreads tighten, sell at the BID (conservative) or ASK (aggressive)
/// 4. Edge = spread_capture − round_trip_commission ($0.65 × 2 per contract)
///
/// Exit triggers (in priority order):
/// - Spread tightened enough that net profit > threshold → SELL
/// - Spread blew out to 2× entry width → STOP LOSS
/// - Max hold time exceeded → TIME EXIT
/// - EOD force close approaching → FORCE CLOSE
/// - Manual operator override → MANUAL CLOSE
use chrono::{Datelike, Timelike, Utc};
use serde::{Deserialize, Serialize};

use crate::config::AthenaConfig;
use crate::position::{ExitReason, OpenPosition, PositionStatus};

/// What the exit engine recommends for a position.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub enum ExitDecision {
    /// Keep holding.
    Hold,
    /// Sell now at the given price.
    SellNow {
        price: f64,
        reason: ExitReason,
        net_profit: f64,
    },
}

/// Evaluate whether a position should be exited.
///
/// This runs on every quote update for every open position.
/// It must be FAST — no I/O, no allocations on the hot path.
pub fn evaluate_exit(position: &OpenPosition, config: &AthenaConfig) -> ExitDecision {
    // Only evaluate open positions
    if position.status != PositionStatus::Open {
        return ExitDecision::Hold;
    }

    let current_bid = position.current_bid;
    let current_ask = position.current_ask;

    // Guard: need valid quotes
    if current_bid <= 0.0 || current_ask <= 0.0 {
        return ExitDecision::Hold;
    }

    let current_spread = current_ask - current_bid;
    let entry_spread = position.entry_spread;

    // ── 1. Check EOD force-close ──────────────────────────────
    let (eod_hour, eod_minute) = config.eod_force_close_time();
    let now = Utc::now();
    // Convert to ET (UTC-4 during EDT, UTC-5 during EST)
    // Use a simple offset — production would use chrono-tz
    let et_hour = if now.month() >= 3 && now.month() <= 11 {
        (now.hour() + 24 - 4) % 24 // EDT
    } else {
        (now.hour() + 24 - 5) % 24 // EST
    };
    let et_minute = now.minute();

    if et_hour > eod_hour || (et_hour == eod_hour && et_minute >= eod_minute) {
        let sell_price = current_bid;
        let gross = (sell_price - position.entry_price) * 100.0 * position.qty as f64;
        let net = gross - position.total_commission();
        return ExitDecision::SellNow {
            price: sell_price,
            reason: ExitReason::EodForceClose,
            net_profit: net,
        };
    }

    // ── 2. Check max hold time ────────────────────────────────
    if position.hold_minutes() >= config.exit_max_hold_minutes {
        let sell_price = current_bid;
        let gross = (sell_price - position.entry_price) * 100.0 * position.qty as f64;
        let net = gross - position.total_commission();
        return ExitDecision::SellNow {
            price: sell_price,
            reason: ExitReason::MaxHoldTime,
            net_profit: net,
        };
    }

    // ── 3. Check spread blowout (stop-loss) ───────────────────
    if entry_spread > 0.0 && current_spread > entry_spread * config.exit_stop_loss_spread_mult {
        let sell_price = current_bid;
        let gross = (sell_price - position.entry_price) * 100.0 * position.qty as f64;
        let net = gross - position.total_commission();
        return ExitDecision::SellNow {
            price: sell_price,
            reason: ExitReason::SpreadBlowout,
            net_profit: net,
        };
    }

    // ── 4. Check spread tightening (profit target) ────────────
    let spread_compression = position.spread_compression_ratio();
    let spread_tightened = spread_compression >= config.exit_spread_tighten_pct;

    if spread_tightened {
        // Sell at the bid (conservative — we're market-selling into the spread)
        let sell_price = current_bid;
        let gross = (sell_price - position.entry_price) * 100.0 * position.qty as f64;
        let net = gross - position.total_commission();

        if net >= config.exit_min_net_profit {
            return ExitDecision::SellNow {
                price: sell_price,
                reason: ExitReason::SpreadTightened,
                net_profit: net,
            };
        }
    }

    // ── 5. Check pure profit target (price moved in our favor) ─
    let gross_pct = if position.entry_price > 0.0 {
        (current_bid - position.entry_price) / position.entry_price
    } else {
        0.0
    };

    // If we're up 15%+ on the contract price itself, take profit regardless of spread
    if gross_pct >= 0.15 {
        let sell_price = current_bid;
        let gross = (sell_price - position.entry_price) * 100.0 * position.qty as f64;
        let net = gross - position.total_commission();
        if net > 0.0 {
            return ExitDecision::SellNow {
                price: sell_price,
                reason: ExitReason::ProfitTarget,
                net_profit: net,
            };
        }
    }

    // ── 6. Check pure stop-loss (price moved against us) ──────
    if gross_pct <= -0.30 {
        let sell_price = current_bid;
        let gross = (sell_price - position.entry_price) * 100.0 * position.qty as f64;
        let net = gross - position.total_commission();
        return ExitDecision::SellNow {
            price: sell_price,
            reason: ExitReason::StopLoss,
            net_profit: net,
        };
    }

    ExitDecision::Hold
}

/// Calculate the theoretical edge on a spread-scalp entry.
///
/// Returns the expected net profit per contract if we buy at `buy_price`
/// and sell when the spread tightens to `target_sell_price`.
pub fn calculate_edge(
    buy_price: f64,
    target_sell_price: f64,
    qty: i32,
    commission_per_contract: f64,
) -> f64 {
    let gross = (target_sell_price - buy_price) * 100.0 * qty as f64;
    let commission = 2.0 * commission_per_contract * qty as f64;
    gross - commission
}

/// Check if an entry signal has enough edge to cover commissions.
///
/// For IB at $0.65/contract, round-trip is $1.30/contract.
/// With 1 contract (100 shares), you need the spread to move $0.013/share net.
pub fn passes_commission_gate(
    entry_bid: f64,
    entry_ask: f64,
    qty: i32,
    commission_per_contract: f64,
    min_net_profit: f64,
) -> bool {
    let spread = entry_ask - entry_bid;
    let _mid = (entry_bid + entry_ask) / 2.0;

    // Best case: we buy at bid, spread tightens to zero, we sell at our entry + full spread capture
    let best_case_sell = entry_bid + spread;
    let edge = calculate_edge(entry_bid, best_case_sell, qty, commission_per_contract);

    // The theoretical max edge must exceed our minimum net profit target
    edge >= min_net_profit
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::position::OpenPosition;

    fn test_config() -> AthenaConfig {
        AthenaConfig {
            broker: "alpaca".into(),
            auto_execute: false,
            ib_host: "127.0.0.1".into(),
            ib_port: 4002,
            ib_client_id: 100,
            ib_paper: true,
            alpaca_api_key: "".into(),
            alpaca_secret_key: "".into(),
            alpaca_data_feed: "opra".into(),
            alpaca_paper: true,
            alpaca_endpoint: "https://paper-api.alpaca.markets".into(),
            udp_ip: "127.0.0.1".into(),
            udp_port: 5005,
            min_spread_pct: 0.05,
            max_spread_pct: 0.20,
            min_bid_size: 10,
            min_open_interest: 100,
            exit_spread_tighten_pct: 0.40,
            exit_commission_per_contract: 0.65,
            exit_min_net_profit: 0.50,
            exit_stop_loss_spread_mult: 2.0,
            exit_eod_force_close: "23:59".into(),
            exit_max_hold_minutes: 120,
            order_qty: 1,
            rsi_oversold: 30.0,
            rsi_overbought: 70.0,
            // Module 1: BOX Scanner
            box_candle_lookback: 5,
            box_timeframe_sec: 60,
            volume_bubble_threshold: 3.0,
            min_open_interest_vix: 100_000,
            greeks_min_gamma: 0.03,
            greeks_delta_min: 0.25,
            greeks_delta_max: 0.55,
            // Module 2: Stealth Bidder
            stealth_trigger_tolerance: 0.02,
            stealth_fill_timeout_ms: 2000,
            stealth_max_pending: 5,
            // Module 3: Exit Scalper
            theta_tier1_max_hold_min: 15,
            theta_tier2_max_hold_min: 60,
            theta_tier3_max_hold_min: 120,
            exit_box_ceiling_pct: 0.97,
            // IB Cash Account
            ib_account_id: "DQ248904".into(),
            ib_cash_only: true,
            // Python
            python_path: "python".into(),
            brain_script_path: "".into(),
            screener_script_path: "".into(),
        }
    }

    #[test]
    fn test_commission_gate_passes() {
        // Spread of $0.20 on 1 contract = $20 gross edge
        // Commission: $1.30 round trip
        // Net: $18.70 — easily passes
        assert!(passes_commission_gate(1.00, 1.20, 1, 0.65, 0.50));
    }

    #[test]
    fn test_commission_gate_fails_tight_spread() {
        // Spread of $0.01 on 1 contract = $1.00 gross edge
        // Commission: $1.30 round trip
        // Net: -$0.30 — fails
        assert!(!passes_commission_gate(1.00, 1.01, 1, 0.65, 0.50));
    }

    #[test]
    fn test_edge_calculation() {
        let edge = calculate_edge(1.00, 1.10, 1, 0.65);
        // Gross: $10.00, Commission: $1.30, Net: $8.70
        assert!((edge - 8.70).abs() < 0.01);
    }

    #[test]
    fn test_edge_calculation_multiple_contracts() {
        let edge = calculate_edge(1.00, 1.10, 5, 0.65);
        // Gross: $50.00, Commission: $6.50, Net: $43.50
        assert!((edge - 43.50).abs() < 0.01);
    }

    #[test]
    fn test_spread_tightened_exit() {
        let config = test_config();
        let mut pos = OpenPosition::new(
            "TQQQ260417C00050000".into(),
            "TQQQ".into(),
            "C".into(),
            "system".into(),
            1,
            1.00, // entry at bid
            1.00, // bid
            1.20, // ask → spread = 0.20
            0.65,
        );
        pos.status = PositionStatus::Open;

        // Spread tightens from 0.20 to 0.08 (60% compression > 40% threshold)
        pos.update_quote(1.12, 1.20);

        let decision = evaluate_exit(&pos, &config);
        match decision {
            ExitDecision::SellNow { reason, net_profit, .. } => {
                assert!(matches!(reason, ExitReason::SpreadTightened));
                assert!(net_profit > 0.0);
            }
            _ => panic!("Expected SellNow for spread tightening"),
        }
    }

    #[test]
    fn test_spread_blowout_stop_loss() {
        let config = test_config();
        let mut pos = OpenPosition::new(
            "TQQQ260417C00050000".into(),
            "TQQQ".into(),
            "C".into(),
            "system".into(),
            1,
            1.00,
            1.00,
            1.20, // spread = 0.20
            0.65,
        );
        pos.status = PositionStatus::Open;

        // Spread blows out to 0.50 (2.5x entry spread, > 2x stop)
        pos.update_quote(0.90, 1.40);

        let decision = evaluate_exit(&pos, &config);
        match decision {
            ExitDecision::SellNow { reason, .. } => {
                assert!(matches!(reason, ExitReason::SpreadBlowout));
            }
            _ => panic!("Expected stop loss on spread blowout"),
        }
    }
}
