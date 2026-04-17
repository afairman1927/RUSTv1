/// Stealth Bidder — Module 2 of the 3-module order routing system.
///
/// Anti-detection order placement strategy:
///   1. DO NOT place pending limit orders that sit visible in the book
///   2. "Shadow" the spread — monitor bid/ask without showing intent
///   3. When the spread WIDENS to our target zone → fire the order
///   4. Use IOC or short-lived limits to minimize exposure to dark pool scanners
///
/// Why stealth matters:
///   "Big money" runs scanners that detect patterns in pending orders.
///   If they see consistent limit buys at specific levels, they can:
///   - Front-run our entries (buy before us, sell to us at higher price)
///   - Hunt our stops (push price through our visible levels)
///   - Fade our positions (take the other side with size)
///
/// By hiding our intent until the last moment, we trade more like a market maker
/// than a retail trader — only revealing our hand when the spread alignment is perfect.
use std::collections::HashMap;

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};

use crate::candle_box::{BoxZone, CandleBox};
use crate::greeks_gate::{GreeksGate, GreeksGateResult, GreeksSnapshot};
use crate::volume_detector::VolumeBubble;

/// The lifecycle state of a stealth entry.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub enum StealthState {
    /// Watching the spread, not showing any intent.
    Shadowing,
    /// Spread just hit our zone — preparing to fire.
    ReadyToFire,
    /// Order sent to broker, waiting for fill.
    WaitingFill {
        order_id: String,
        fired_at: DateTime<Utc>,
    },
    /// Order filled — handing off to Module 3 (exit scalper).
    Filled {
        fill_price: f64,
        fill_qty: i32,
        filled_at: DateTime<Utc>,
    },
    /// Order not filled in time — cancelled.
    Cancelled {
        reason: String,
    },
    /// Entry signal expired (setup no longer valid).
    Expired {
        reason: String,
    },
}

/// A single stealth entry being tracked.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StealthEntry {
    /// Unique ID for this stealth entry.
    pub id: String,
    /// OPRA symbol (e.g., "VIX260617C00065000").
    pub symbol: String,
    /// Underlying ticker.
    pub underlying: String,
    /// "C" or "P".
    pub option_type: String,
    /// Target entry price (near the bottom of the BOX).
    pub target_bid: f64,
    /// Maximum spread we'll accept (wider = better for us on entry).
    pub min_spread: f64,
    /// Expected exit target (near the top of the BOX).
    pub exit_target: f64,
    /// How close the market must come to our target before we fire.
    pub trigger_tolerance: f64,
    /// Current lifecycle state.
    pub state: StealthState,
    /// When this stealth entry was created.
    pub created_at: DateTime<Utc>,
    /// Maximum age before the entry expires (seconds).
    pub max_age_sec: i64,
    /// Latest bid we've observed.
    pub last_bid: f64,
    /// Latest ask we've observed.
    pub last_ask: f64,
    /// How many times we've checked the spread.
    pub check_count: u64,
    /// How many times the spread was in range but we didn't fire (e.g., volume too low).
    pub near_miss_count: u64,
    /// Source signal info.
    pub source: String,
    /// Greeks snapshot at entry evaluation time.
    pub greeks: Option<GreeksSnapshot>,
    /// Volume bubble state when entry was evaluated.
    pub volume_bubble: Option<VolumeBubble>,
}

/// What the stealth bidder's tick evaluation produces.
#[derive(Debug, Clone)]
pub enum StealthAction {
    /// Continue shadowing — spread not in range yet.
    KeepShadowing,
    /// Spread is in range — fire the limit order NOW.
    FireOrder {
        entry_id: String,
        symbol: String,
        limit_price: f64,
        qty: i32,
    },
    /// Cancel a pending order that hasn't filled.
    CancelOrder {
        entry_id: String,
        order_id: String,
        reason: String,
    },
    /// Expire this entry — setup is gone.
    ExpireEntry {
        entry_id: String,
        reason: String,
    },
    /// Entry was filled — hand off to Module 3.
    HandoffToExitScalper {
        entry_id: String,
        symbol: String,
        fill_price: f64,
        fill_qty: i32,
        exit_target: f64,
    },
}

/// The main stealth bidder — manages multiple concurrent stealth entries.
pub struct StealthBidder {
    /// Active stealth entries by ID.
    entries: HashMap<String, StealthEntry>,
    /// How close to our target bid the market must come before we fire.
    pub trigger_tolerance: f64,
    /// Maximum time (ms) to wait for a fill after firing.
    pub fill_timeout_ms: u64,
    /// Maximum number of simultaneous stealth entries.
    pub max_pending: usize,
    /// Default order quantity (contracts).
    pub default_qty: i32,
    /// Maximum entry age in seconds before expiring.
    pub max_entry_age_sec: i64,
    /// Greeks gate for entry validation.
    pub greeks_gate: GreeksGate,
    /// Entry counter for ID generation.
    next_id: u64,
}

impl StealthBidder {
    /// Create a new stealth bidder.
    pub fn new(
        trigger_tolerance: f64,
        fill_timeout_ms: u64,
        max_pending: usize,
        default_qty: i32,
        max_entry_age_sec: i64,
    ) -> Self {
        Self {
            entries: HashMap::new(),
            trigger_tolerance,
            fill_timeout_ms,
            max_pending,
            default_qty,
            max_entry_age_sec,
            greeks_gate: GreeksGate::with_defaults(),
            next_id: 1,
        }
    }

    /// Register a new stealth entry from Module 1's signal.
    ///
    /// This does NOT place any orders — it just starts shadowing the spread.
    pub fn register_entry(
        &mut self,
        symbol: String,
        underlying: String,
        option_type: String,
        target_bid: f64,
        exit_target: f64,
        min_spread: f64,
        greeks: Option<GreeksSnapshot>,
        volume_bubble: Option<VolumeBubble>,
        source: String,
    ) -> Result<String, String> {
        // Check capacity
        let active_count = self
            .entries
            .values()
            .filter(|e| matches!(e.state, StealthState::Shadowing | StealthState::ReadyToFire | StealthState::WaitingFill { .. }))
            .count();

        if active_count >= self.max_pending {
            return Err(format!(
                "Max pending stealth entries reached ({}/{})",
                active_count, self.max_pending
            ));
        }

        // Check if we're already tracking this symbol
        if self.entries.values().any(|e| {
            e.symbol == symbol
                && matches!(
                    e.state,
                    StealthState::Shadowing | StealthState::ReadyToFire | StealthState::WaitingFill { .. }
                )
        }) {
            return Err(format!("Already tracking stealth entry for {}", symbol));
        }

        // Validate Greeks if available
        if let Some(ref g) = greeks {
            match self.greeks_gate.evaluate_entry(g) {
                GreeksGateResult::Fail { reasons } => {
                    return Err(format!(
                        "Greeks gate rejected {}: {}",
                        symbol,
                        reasons.join("; ")
                    ));
                }
                GreeksGateResult::Caution { warnings, .. } => {
                    log::warn!(
                        "[STEALTH] Entering {} with caution: {}",
                        symbol,
                        warnings.join("; ")
                    );
                }
                GreeksGateResult::Pass { edge_score, .. } => {
                    log::info!(
                        "[STEALTH] Greeks gate passed for {} — edge score: {:.1}",
                        symbol,
                        edge_score
                    );
                }
            }
        }

        let id = format!("stealth-{}-{}", self.next_id, symbol);
        self.next_id += 1;

        let entry = StealthEntry {
            id: id.clone(),
            symbol,
            underlying,
            option_type,
            target_bid,
            min_spread,
            exit_target,
            trigger_tolerance: self.trigger_tolerance,
            state: StealthState::Shadowing,
            created_at: Utc::now(),
            max_age_sec: self.max_entry_age_sec,
            last_bid: 0.0,
            last_ask: 0.0,
            check_count: 0,
            near_miss_count: 0,
            source,
            greeks,
            volume_bubble,
        };

        log::info!(
            "[STEALTH] Registered entry {} — shadowing {} @ target ${:.2} exit ${:.2}",
            entry.id, entry.symbol, entry.target_bid, entry.exit_target
        );

        self.entries.insert(id.clone(), entry);
        Ok(id)
    }

    /// Called on every quote update — evaluate all stealth entries.
    ///
    /// Returns a list of actions to take (fire orders, cancel, expire, etc).
    pub fn on_quote(
        &mut self,
        symbol: &str,
        bid: f64,
        ask: f64,
        box_state: Option<&CandleBox>,
    ) -> Vec<StealthAction> {
        let mut actions = Vec::new();
        let now = Utc::now();

        // Find entries for this symbol
        let entry_ids: Vec<String> = self
            .entries
            .iter()
            .filter(|(_, e)| e.symbol == symbol)
            .map(|(id, _)| id.clone())
            .collect();

        for entry_id in entry_ids {
            if let Some(entry) = self.entries.get_mut(&entry_id) {
                entry.last_bid = bid;
                entry.last_ask = ask;
                entry.check_count += 1;

                match &entry.state {
                    StealthState::Shadowing | StealthState::ReadyToFire => {
                        // Check expiry
                        let age = (now - entry.created_at).num_seconds();
                        if age > entry.max_age_sec {
                            entry.state = StealthState::Expired {
                                reason: "Max age exceeded".into(),
                            };
                            actions.push(StealthAction::ExpireEntry {
                                entry_id: entry.id.clone(),
                                reason: "Max age exceeded".into(),
                            });
                            continue;
                        }

                        // Check if BOX zone is still valid (if we have box state)
                        if let Some(bx) = box_state {
                            let zone = bx.zone(bid, 0.15, 0.15);
                            if zone == BoxZone::Breakdown {
                                entry.state = StealthState::Expired {
                                    reason: "Price broke below BOX — setup invalidated".into(),
                                };
                                actions.push(StealthAction::ExpireEntry {
                                    entry_id: entry.id.clone(),
                                    reason: "Price broke below BOX".into(),
                                });
                                continue;
                            }
                        }

                        // THE CORE LOGIC: Is the spread alignment right?
                        let spread = ask - bid;
                        let bid_near_target =
                            (bid - entry.target_bid).abs() <= entry.trigger_tolerance;
                        let spread_wide_enough = spread >= entry.min_spread;

                        if bid_near_target && spread_wide_enough {
                            // → FIRE THE ORDER
                            // Buy at current bid (or bid + $0.01 for fill priority)
                            let limit_price = bid + 0.01;

                            log::info!(
                                "[STEALTH] FIRING {} — bid={:.2} ask={:.2} spread={:.2} target={:.2}",
                                entry.symbol, bid, ask, spread, entry.target_bid
                            );

                            entry.state = StealthState::ReadyToFire;
                            actions.push(StealthAction::FireOrder {
                                entry_id: entry.id.clone(),
                                symbol: entry.symbol.clone(),
                                limit_price,
                                qty: self.default_qty,
                            });
                        } else if bid_near_target && !spread_wide_enough {
                            // Almost there but spread is too tight — near miss
                            entry.near_miss_count += 1;
                        }
                    }
                    StealthState::WaitingFill { fired_at, .. } => {
                        // Check fill timeout
                        let elapsed_ms = (now - *fired_at).num_milliseconds() as u64;
                        if elapsed_ms > self.fill_timeout_ms {
                            if let StealthState::WaitingFill { order_id, .. } = &entry.state {
                                let oid = order_id.clone();
                                actions.push(StealthAction::CancelOrder {
                                    entry_id: entry.id.clone(),
                                    order_id: oid,
                                    reason: "Fill timeout".into(),
                                });
                                // Go back to shadowing (try again)
                                entry.state = StealthState::Shadowing;
                            }
                        }
                    }
                    _ => {
                        // Already filled, cancelled, or expired — nothing to do
                    }
                }
            }
        }

        actions
    }

    /// Mark an entry as having its order sent to the broker.
    pub fn order_sent(&mut self, entry_id: &str, order_id: String) {
        if let Some(entry) = self.entries.get_mut(entry_id) {
            entry.state = StealthState::WaitingFill {
                order_id,
                fired_at: Utc::now(),
            };
        }
    }

    /// Mark an entry as filled — triggers handoff to Module 3.
    pub fn order_filled(
        &mut self,
        entry_id: &str,
        fill_price: f64,
        fill_qty: i32,
    ) -> Option<StealthAction> {
        if let Some(entry) = self.entries.get_mut(entry_id) {
            entry.state = StealthState::Filled {
                fill_price,
                fill_qty,
                filled_at: Utc::now(),
            };

            return Some(StealthAction::HandoffToExitScalper {
                entry_id: entry.id.clone(),
                symbol: entry.symbol.clone(),
                fill_price,
                fill_qty,
                exit_target: entry.exit_target,
            });
        }
        None
    }

    /// Get the count of active (shadowing or waiting-fill) entries.
    pub fn active_count(&self) -> usize {
        self.entries
            .values()
            .filter(|e| {
                matches!(
                    e.state,
                    StealthState::Shadowing | StealthState::ReadyToFire | StealthState::WaitingFill { .. }
                )
            })
            .count()
    }

    /// Get all entries (for UI display).
    pub fn all_entries(&self) -> Vec<&StealthEntry> {
        self.entries.values().collect()
    }

    /// Get active entries only (for UI display).
    pub fn active_entries(&self) -> Vec<&StealthEntry> {
        self.entries
            .values()
            .filter(|e| {
                matches!(
                    e.state,
                    StealthState::Shadowing | StealthState::ReadyToFire | StealthState::WaitingFill { .. }
                )
            })
            .collect()
    }

    /// Remove completed/expired entries older than the given age.
    pub fn prune_old(&mut self, max_age_sec: i64) {
        let now = Utc::now();
        self.entries.retain(|_, entry| {
            let age = (now - entry.created_at).num_seconds();
            if age > max_age_sec {
                matches!(
                    entry.state,
                    StealthState::Shadowing | StealthState::ReadyToFire | StealthState::WaitingFill { .. }
                )
            } else {
                true
            }
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn make_bidder() -> StealthBidder {
        StealthBidder::new(
            0.02,    // trigger_tolerance: $0.02
            2000,    // fill_timeout_ms: 2 seconds
            5,       // max_pending: 5
            1,       // default_qty: 1 contract
            300,     // max_entry_age_sec: 5 minutes
        )
    }

    #[test]
    fn test_register_entry() {
        let mut bidder = make_bidder();
        let result = bidder.register_entry(
            "VIX260617C00065000".into(),
            "VIX".into(),
            "C".into(),
            1.50,  // target bid
            1.90,  // exit target
            0.05,  // min spread
            None,  // no greeks
            None,  // no volume bubble
            "scanner".into(),
        );
        assert!(result.is_ok());
        assert_eq!(bidder.active_count(), 1);
    }

    #[test]
    fn test_duplicate_symbol_rejected() {
        let mut bidder = make_bidder();
        bidder.register_entry(
            "VIX260617C00065000".into(),
            "VIX".into(),
            "C".into(),
            1.50, 1.90, 0.05, None, None, "scanner".into(),
        ).unwrap();

        let result = bidder.register_entry(
            "VIX260617C00065000".into(),
            "VIX".into(),
            "C".into(),
            1.45, 1.85, 0.05, None, None, "scanner".into(),
        );
        assert!(result.is_err());
    }

    #[test]
    fn test_fire_order_on_spread_alignment() {
        let mut bidder = make_bidder();
        bidder.register_entry(
            "TQQQ260417C00050000".into(),
            "TQQQ".into(),
            "C".into(),
            1.00,  // target bid
            1.40,  // exit target
            0.08,  // min spread
            None, None, "scanner".into(),
        ).unwrap();

        // Quote: bid=0.99, ask=1.09 — spread=0.10 > 0.08, bid within $0.02 of target
        let actions = bidder.on_quote("TQQQ260417C00050000", 0.99, 1.09, None);

        assert!(actions.iter().any(|a| matches!(a, StealthAction::FireOrder { .. })));
    }

    #[test]
    fn test_no_fire_when_spread_tight() {
        let mut bidder = make_bidder();
        bidder.register_entry(
            "TQQQ260417C00050000".into(),
            "TQQQ".into(),
            "C".into(),
            1.00, 1.40, 0.08, None, None, "scanner".into(),
        ).unwrap();

        // Quote: bid=1.00, ask=1.03 — spread=0.03 < 0.08 (too tight)
        let actions = bidder.on_quote("TQQQ260417C00050000", 1.00, 1.03, None);

        assert!(!actions.iter().any(|a| matches!(a, StealthAction::FireOrder { .. })));
    }

    #[test]
    fn test_no_fire_when_bid_far_from_target() {
        let mut bidder = make_bidder();
        bidder.register_entry(
            "TQQQ260417C00050000".into(),
            "TQQQ".into(),
            "C".into(),
            1.00, 1.40, 0.08, None, None, "scanner".into(),
        ).unwrap();

        // Quote: bid=1.20, ask=1.35 — spread wide but bid far from target
        let actions = bidder.on_quote("TQQQ260417C00050000", 1.20, 1.35, None);

        assert!(!actions.iter().any(|a| matches!(a, StealthAction::FireOrder { .. })));
    }

    #[test]
    fn test_handoff_on_fill() {
        let mut bidder = make_bidder();
        let entry_id = bidder.register_entry(
            "TQQQ260417C00050000".into(),
            "TQQQ".into(),
            "C".into(),
            1.00, 1.40, 0.08, None, None, "scanner".into(),
        ).unwrap();

        // Simulate order sent
        bidder.order_sent(&entry_id, "alpaca-order-123".into());

        // Simulate fill
        let action = bidder.order_filled(&entry_id, 1.01, 1);
        assert!(matches!(action, Some(StealthAction::HandoffToExitScalper { .. })));
    }

    #[test]
    fn test_max_pending_limit() {
        let mut bidder = make_bidder(); // max_pending = 5

        for i in 0..5 {
            bidder.register_entry(
                format!("SYM{}260417C00050000", i),
                format!("SYM{}", i),
                "C".into(),
                1.00, 1.40, 0.08, None, None, "scanner".into(),
            ).unwrap();
        }

        // 6th should fail
        let result = bidder.register_entry(
            "SYM5260417C00050000".into(),
            "SYM5".into(),
            "C".into(),
            1.00, 1.40, 0.08, None, None, "scanner".into(),
        );
        assert!(result.is_err());
    }
}
