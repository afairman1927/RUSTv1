/// UDP Signal Receiver — listens for enriched trade signals from the Python brain.
///
/// Enhanced signal format (comma-separated):
///   BUY,{symbol},{limit_price},{spread_pct},{bid},{ask},{bid_size},{ask_size},{timestamp}
///
/// Example:
///   BUY,TQQQ260417C00050000,0.77,0.0833,0.73,0.81,45,120,1776281861.475
use serde::{Deserialize, Serialize};
use std::sync::Arc;
use tokio::net::UdpSocket;

use crate::config::AthenaConfig;
use crate::ib_engine::ExecutionEngine;

/// A parsed trade signal from the brain.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TradeSignal {
    /// BUY or SELL
    pub action: String,
    /// OPRA symbol (e.g. "TQQQ260417C00050000")
    pub symbol: String,
    /// Underlying ticker extracted from the option symbol
    pub underlying: String,
    /// "C" or "P"
    pub opt_type: String,
    /// Suggested limit price (usually mid-price)
    pub limit_price: f64,
    /// Spread as a percentage of bid
    pub spread_pct: f64,
    /// Current bid
    pub bid: f64,
    /// Current ask
    pub ask: f64,
    /// Bid size (number of contracts)
    pub bid_size: i32,
    /// Ask size (number of contracts)
    pub ask_size: i32,
    /// Source identifier
    pub source: String,
    /// Timestamp
    pub timestamp: f64,
    /// CatBoost confidence score (0.0–1.0). Optional — defaults to 0.0.
    pub confidence: f64,
}

impl TradeSignal {
    /// Parse an enriched signal from the brain.
    ///
    /// Supports both the old format (4 fields) and new enriched format (9 fields).
    pub fn parse(message: &str) -> Result<Self, String> {
        let parts: Vec<&str> = message.split(',').collect();

        if parts.len() < 4 {
            return Err("Malformed signal — need at least 4 fields".into());
        }

        let action = parts[0].trim().to_uppercase();
        let symbol = parts[1].trim().to_uppercase();
        let limit_price: f64 = parts[2]
            .trim()
            .parse()
            .map_err(|_| "Invalid limit price")?;
        let spread_pct: f64 = parts[3]
            .trim()
            .parse()
            .map_err(|_| "Invalid spread_pct")?;

        // Extract underlying and option type from OPRA symbol
        // Format: ROOT + YYMMDD + C/P + KKKKKKKK
        let (underlying, opt_type) = parse_opra_symbol(&symbol);

        // Enriched fields (optional — backwards compatible)
        let bid = parts
            .get(4)
            .and_then(|v| v.trim().parse().ok())
            .unwrap_or(0.0);
        let ask = parts
            .get(5)
            .and_then(|v| v.trim().parse().ok())
            .unwrap_or(0.0);
        let bid_size = parts
            .get(6)
            .and_then(|v| v.trim().parse().ok())
            .unwrap_or(0);
        let ask_size = parts
            .get(7)
            .and_then(|v| v.trim().parse().ok())
            .unwrap_or(0);
        let timestamp = parts
            .get(8)
            .and_then(|v| v.trim().parse().ok())
            .unwrap_or(0.0);

        // If bid/ask not in signal, estimate from limit and spread
        let (bid_final, ask_final) = if bid > 0.0 && ask > 0.0 {
            (bid, ask)
        } else {
            let half_spread = limit_price * spread_pct / 2.0;
            (limit_price - half_spread, limit_price + half_spread)
        };

        let confidence = parts
            .get(9)
            .and_then(|v| v.trim().parse().ok())
            .unwrap_or(0.0);

        Ok(TradeSignal {
            action,
            symbol,
            underlying,
            opt_type,
            limit_price,
            spread_pct,
            bid: bid_final,
            ask: ask_final,
            bid_size,
            ask_size,
            source: "brain".into(),
            timestamp,
            confidence,
        })
    }
}

/// Extract the underlying ticker and option type from an OPRA symbol.
///
/// OPRA format: ROOT + YYMMDD + C/P + STRIKE(8 digits)
/// Example: TQQQ260417C00050000 → ("TQQQ", "C")
fn parse_opra_symbol(symbol: &str) -> (String, String) {
    // Find the date portion (6 digits followed by C or P)
    // Walk backwards from the end: last 8 = strike, before that = C/P, before that = 6-digit date
    let s = symbol.trim();
    if s.len() < 15 {
        return (s.to_string(), "C".to_string());
    }

    // The C/P indicator is at position len-9 (8 strike digits + 1 type char from end)
    let cp_idx = s.len() - 9;
    let opt_char = &s[cp_idx..cp_idx + 1];
    let opt_type = if opt_char == "P" {
        "P".to_string()
    } else {
        "C".to_string()
    };

    // Root is everything before the 6-digit date (which is at cp_idx - 6)
    let root_end = cp_idx.saturating_sub(6);
    let underlying = s[..root_end].trim().to_string();

    (
        if underlying.is_empty() {
            s.to_string()
        } else {
            underlying
        },
        opt_type,
    )
}

/// Start the UDP signal listener. Runs forever, forwarding parsed signals
/// to the execution engine.
pub async fn start_signal_listener(
    config: &AthenaConfig,
    engine: Arc<ExecutionEngine>,
) -> Result<(), String> {
    let bind_addr = format!("{}:{}", config.udp_ip, config.udp_port);
    let socket = UdpSocket::bind(&bind_addr)
        .await
        .map_err(|e| format!("Failed to bind UDP socket on {}: {}", bind_addr, e))?;

    log::info!(
        "[SIGNAL_RX] Listening for trade signals on UDP {}",
        bind_addr
    );

    let mut buf = [0u8; 2048];

    loop {
        match socket.recv_from(&mut buf).await {
            Ok((len, addr)) => {
                let message = String::from_utf8_lossy(&buf[..len]).to_string();
                log::debug!("[SIGNAL_RX] Received from {}: {}", addr, message);

                match TradeSignal::parse(&message) {
                    Ok(signal) => {
                        log::info!(
                            "[SIGNAL_RX] Parsed signal: {} {} @ {:.2} spread={:.4} bid={:.2} ask={:.2}",
                            signal.action,
                            signal.symbol,
                            signal.limit_price,
                            signal.spread_pct,
                            signal.bid,
                            signal.ask
                        );
                        engine.process_signal(signal);
                    }
                    Err(e) => {
                        log::warn!("[SIGNAL_RX] Failed to parse signal: {} — raw: {}", e, message);
                    }
                }
            }
            Err(e) => {
                log::error!("[SIGNAL_RX] UDP recv error: {}", e);
                tokio::time::sleep(tokio::time::Duration::from_secs(1)).await;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_enriched_signal() {
        let msg = "BUY,TQQQ260417C00050000,0.77,0.0833,0.73,0.81,45,120,1776281861.475";
        let signal = TradeSignal::parse(msg).unwrap();
        assert_eq!(signal.action, "BUY");
        assert_eq!(signal.symbol, "TQQQ260417C00050000");
        assert_eq!(signal.underlying, "TQQQ");
        assert_eq!(signal.opt_type, "C");
        assert!((signal.limit_price - 0.77).abs() < 0.001);
        assert!((signal.bid - 0.73).abs() < 0.001);
        assert!((signal.ask - 0.81).abs() < 0.001);
        assert_eq!(signal.bid_size, 45);
        assert_eq!(signal.ask_size, 120);
    }

    #[test]
    fn test_parse_legacy_signal() {
        let msg = "BUY,TQQQ260417C00050000,0.77,0.0833,1776281861.475";
        let signal = TradeSignal::parse(msg).unwrap();
        assert_eq!(signal.action, "BUY");
        assert_eq!(signal.symbol, "TQQQ260417C00050000");
        // bid/ask should be estimated from mid and spread
        assert!(signal.bid > 0.0);
        assert!(signal.ask > 0.0);
    }

    #[test]
    fn test_parse_put_symbol() {
        let msg = "BUY,SPY260417P00420000,2.50,0.10,2.40,2.65,100,200,123.456";
        let signal = TradeSignal::parse(msg).unwrap();
        assert_eq!(signal.underlying, "SPY");
        assert_eq!(signal.opt_type, "P");
    }

    #[test]
    fn test_opra_parse() {
        let (root, opt) = parse_opra_symbol("TQQQ260417C00050000");
        assert_eq!(root, "TQQQ");
        assert_eq!(opt, "C");

        let (root2, opt2) = parse_opra_symbol("SPY260418P00420000");
        assert_eq!(root2, "SPY");
        assert_eq!(opt2, "P");

        let (root3, opt3) = parse_opra_symbol("NVDA260117C00900000");
        assert_eq!(root3, "NVDA");
        assert_eq!(opt3, "C");
    }
}
