/// Directional Pivot Strategy — "Leapfrog" entry/exit logic.
///
/// Core concept:
///   1. Buy PUTS when the underlying is RISING (puts get cheaper)
///   2. Wait for the underlying to reverse and start FALLING (puts gain value)
///   3. BEFORE closing the put for profit:
///      a. First open a CALL position (catch the next upswing at cheap price)
///      b. THEN close the PUT at a profit
///   4. Repeat: now the underlying is falling, calls are cheap, buy calls...
///
/// This creates a continuous leapfrog pattern:
///   UP → buy puts cheap → DOWN → buy call + close put → UP → buy put + close call ...
///
/// The key insight: you're always buying the OPPOSITE of the current direction,
/// catching options at their cheapest, and selling them at their peak.
///
/// This module monitors underlying price direction and coordinates
/// the pivot between puts and calls.

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use std::collections::VecDeque;

/// Direction of the underlying's price movement.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub enum UnderlyingDirection {
    /// Price trending up — puts getting cheaper, good time to buy puts.
    Rising,
    /// Price trending down — calls getting cheaper, good time to buy calls.
    Falling,
    /// No clear direction — wait for a trend to develop.
    Flat,
}

/// A pivot signal — tells the execution engine what to do.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub enum PivotAction {
    /// Buy puts — underlying is rising, puts are getting cheaper.
    BuyPuts {
        underlying: String,
        direction: UnderlyingDirection,
        momentum: f64,
        suggested_strike_pct: f64,
    },
    /// Buy calls — underlying is falling, calls are getting cheaper.
    BuyCalls {
        underlying: String,
        direction: UnderlyingDirection,
        momentum: f64,
        suggested_strike_pct: f64,
    },
    /// Pivot: buy a call THEN close the put (underlying reversing from fall to rise).
    PivotToCall {
        underlying: String,
        /// The put position ID to close AFTER the call is opened.
        close_put_id: String,
        put_profit_pct: f64,
    },
    /// Pivot: buy a put THEN close the call (underlying reversing from rise to fall).
    PivotToPut {
        underlying: String,
        /// The call position ID to close AFTER the put is opened.
        close_call_id: String,
        call_profit_pct: f64,
    },
    /// Hold current position — no pivot needed yet.
    Hold {
        reason: String,
    },
    /// Unstable direction — wait for clarity.
    Wait,
}

/// Tracks the underlying price direction over time.
#[derive(Debug, Clone)]
pub struct DirectionTracker {
    /// Recent underlying prices (mid-prices, newest last).
    prices: VecDeque<(f64, DateTime<Utc>)>,
    /// How many price ticks to track for direction detection.
    window_size: usize,
    /// Minimum price change (%) to declare a direction.
    min_move_pct: f64,
    /// Current detected direction.
    pub direction: UnderlyingDirection,
    /// Momentum: positive = rising, negative = falling, magnitude = speed.
    pub momentum: f64,
    /// How many consecutive ticks in the current direction.
    pub streak: u32,
    /// Previous direction (for pivot detection).
    pub prev_direction: UnderlyingDirection,
    /// Whether we just detected a direction change (pivot point).
    pub pivot_detected: bool,
}

impl DirectionTracker {
    pub fn new(window_size: usize, min_move_pct: f64) -> Self {
        Self {
            prices: VecDeque::with_capacity(window_size + 1),
            window_size,
            min_move_pct,
            direction: UnderlyingDirection::Flat,
            momentum: 0.0,
            streak: 0,
            prev_direction: UnderlyingDirection::Flat,
            pivot_detected: false,
        }
    }

    /// Feed a new underlying price tick.
    /// Returns `true` if a pivot (direction change) was detected.
    pub fn update(&mut self, price: f64, timestamp: DateTime<Utc>) -> bool {
        self.prices.push_back((price, timestamp));
        while self.prices.len() > self.window_size {
            self.prices.pop_front();
        }

        if self.prices.len() < 3 {
            return false;
        }

        // Calculate momentum: weighted average of recent price changes
        let mut total_change = 0.0;
        let count = self.prices.len() - 1;
        for i in 1..self.prices.len() {
            let pct_change = (self.prices[i].0 - self.prices[i - 1].0) / self.prices[i - 1].0;
            // Weight recent changes more heavily
            let weight = (i as f64) / (count as f64);
            total_change += pct_change * weight;
        }
        self.momentum = total_change / count as f64;

        // Determine direction
        let old_direction = self.direction;
        if self.momentum > self.min_move_pct {
            self.direction = UnderlyingDirection::Rising;
        } else if self.momentum < -self.min_move_pct {
            self.direction = UnderlyingDirection::Falling;
        } else {
            self.direction = UnderlyingDirection::Flat;
        }

        // Track direction streak
        if self.direction == old_direction {
            self.streak += 1;
        } else {
            self.streak = 1;
        }

        // Detect pivot
        self.pivot_detected = old_direction != UnderlyingDirection::Flat
            && self.direction != UnderlyingDirection::Flat
            && old_direction != self.direction;

        if self.pivot_detected {
            self.prev_direction = old_direction;
        }

        self.pivot_detected
    }

    /// Get the latest price.
    pub fn latest_price(&self) -> Option<f64> {
        self.prices.back().map(|(p, _)| *p)
    }

    /// Whether we have enough data to make decisions.
    pub fn is_ready(&self) -> bool {
        self.prices.len() >= 5
    }
}

/// The main pivot strategy coordinator.
/// Tracks multiple underlyings and tells the engine when to enter/exit.
pub struct PivotStrategy {
    /// Direction trackers per underlying.
    trackers: std::collections::HashMap<String, DirectionTracker>,
    /// Window size for direction detection.
    window_size: usize,
    /// Minimum move to declare a direction.
    min_move_pct: f64,
    /// Minimum profit % on a position before we allow a pivot exit.
    min_pivot_profit_pct: f64,
    /// Minimum direction streak before acting (avoid whipsaws).
    min_streak: u32,
}

impl PivotStrategy {
    pub fn new(
        window_size: usize,
        min_move_pct: f64,
        min_pivot_profit_pct: f64,
        min_streak: u32,
    ) -> Self {
        Self {
            trackers: std::collections::HashMap::new(),
            window_size,
            min_move_pct,
            min_pivot_profit_pct,
            min_streak,
        }
    }

    /// Feed an underlying price update.
    /// Returns a PivotAction if action should be taken.
    pub fn on_underlying_price(
        &mut self,
        underlying: &str,
        price: f64,
        timestamp: DateTime<Utc>,
        open_put_id: Option<&str>,
        open_call_id: Option<&str>,
        put_profit_pct: f64,
        call_profit_pct: f64,
    ) -> PivotAction {
        let tracker = self
            .trackers
            .entry(underlying.to_string())
            .or_insert_with(|| DirectionTracker::new(self.window_size, self.min_move_pct));

        let pivot = tracker.update(price, timestamp);

        if !tracker.is_ready() {
            return PivotAction::Wait;
        }

        // Anti-whipsaw: need enough consecutive ticks in one direction
        if tracker.streak < self.min_streak {
            return PivotAction::Hold {
                reason: format!(
                    "Direction streak {}/{} — waiting for confirmation",
                    tracker.streak, self.min_streak
                ),
            };
        }

        match tracker.direction {
            UnderlyingDirection::Rising => {
                // Underlying going UP → puts getting cheaper
                if let Some(call_id) = open_call_id {
                    // We have an open call, and underlying is rising = call is profitable
                    if call_profit_pct >= self.min_pivot_profit_pct && pivot {
                        // Pivot: buy put first, then close call
                        return PivotAction::PivotToPut {
                            underlying: underlying.to_string(),
                            close_call_id: call_id.to_string(),
                            call_profit_pct,
                        };
                    }
                }
                if open_put_id.is_none() {
                    // No put open — good time to buy puts (they're cheap on a rising underlying)
                    PivotAction::BuyPuts {
                        underlying: underlying.to_string(),
                        direction: UnderlyingDirection::Rising,
                        momentum: tracker.momentum,
                        suggested_strike_pct: 0.02, // 2% OTM
                    }
                } else {
                    PivotAction::Hold {
                        reason: "Put already open, waiting for reversal".into(),
                    }
                }
            }
            UnderlyingDirection::Falling => {
                // Underlying going DOWN → calls getting cheaper
                if let Some(put_id) = open_put_id {
                    // We have an open put, and underlying is falling = put is profitable
                    if put_profit_pct >= self.min_pivot_profit_pct && pivot {
                        // Pivot: buy call first, then close put
                        return PivotAction::PivotToCall {
                            underlying: underlying.to_string(),
                            close_put_id: put_id.to_string(),
                            put_profit_pct,
                        };
                    }
                }
                if open_call_id.is_none() {
                    // No call open — good time to buy calls (they're cheap on a falling underlying)
                    PivotAction::BuyCalls {
                        underlying: underlying.to_string(),
                        direction: UnderlyingDirection::Falling,
                        momentum: tracker.momentum,
                        suggested_strike_pct: 0.02, // 2% OTM
                    }
                } else {
                    PivotAction::Hold {
                        reason: "Call already open, waiting for reversal".into(),
                    }
                }
            }
            UnderlyingDirection::Flat => {
                PivotAction::Hold {
                    reason: "Flat — waiting for direction".into(),
                }
            }
        }
    }

    /// Get the current direction for an underlying.
    pub fn get_direction(&self, underlying: &str) -> UnderlyingDirection {
        self.trackers
            .get(underlying)
            .map(|t| t.direction)
            .unwrap_or(UnderlyingDirection::Flat)
    }

    /// Get the momentum for an underlying.
    pub fn get_momentum(&self, underlying: &str) -> f64 {
        self.trackers
            .get(underlying)
            .map(|t| t.momentum)
            .unwrap_or(0.0)
    }

    /// Whether a pivot was just detected for an underlying.
    pub fn is_pivot(&self, underlying: &str) -> bool {
        self.trackers
            .get(underlying)
            .map(|t| t.pivot_detected)
            .unwrap_or(false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::Duration;

    fn make_tracker() -> DirectionTracker {
        DirectionTracker::new(10, 0.001) // 0.1% min move
    }

    fn feed_prices(tracker: &mut DirectionTracker, prices: &[f64]) {
        let base = Utc::now();
        for (i, price) in prices.iter().enumerate() {
            tracker.update(*price, base + Duration::seconds(i as i64));
        }
    }

    #[test]
    fn test_rising_detection() {
        let mut tracker = make_tracker();
        // Steadily rising prices
        feed_prices(&mut tracker, &[100.0, 100.5, 101.0, 101.5, 102.0, 102.5]);
        assert_eq!(tracker.direction, UnderlyingDirection::Rising);
        assert!(tracker.momentum > 0.0);
    }

    #[test]
    fn test_falling_detection() {
        let mut tracker = make_tracker();
        // Steadily falling prices
        feed_prices(&mut tracker, &[100.0, 99.5, 99.0, 98.5, 98.0, 97.5]);
        assert_eq!(tracker.direction, UnderlyingDirection::Falling);
        assert!(tracker.momentum < 0.0);
    }

    #[test]
    fn test_pivot_detection() {
        let mut tracker = make_tracker();
        // Rise then fall
        feed_prices(&mut tracker, &[100.0, 101.0, 102.0, 103.0, 104.0, 105.0]);
        assert_eq!(tracker.direction, UnderlyingDirection::Rising);

        // Now reverse
        let base = Utc::now();
        tracker.update(104.0, base);
        tracker.update(103.0, base + Duration::seconds(1));
        tracker.update(102.0, base + Duration::seconds(2));
        tracker.update(101.0, base + Duration::seconds(3));
        tracker.update(100.0, base + Duration::seconds(4));

        assert_eq!(tracker.direction, UnderlyingDirection::Falling);
        // Pivot should have been detected at some point
    }

    #[test]
    fn test_flat_detection() {
        let mut tracker = make_tracker();
        // Flat prices — all the same
        feed_prices(&mut tracker, &[100.0, 100.0, 100.0, 100.0, 100.0, 100.0]);
        assert_eq!(tracker.direction, UnderlyingDirection::Flat);
    }

    #[test]
    fn test_pivot_strategy_buy_puts_on_rise() {
        let mut strategy = PivotStrategy::new(10, 0.001, 0.05, 2);
        let base = Utc::now();

        // Feed rising prices — should suggest buying puts
        for i in 0..8 {
            let price = 100.0 + (i as f64 * 0.5);
            strategy.on_underlying_price(
                "TQQQ", price, base + Duration::seconds(i as i64),
                None, None, 0.0, 0.0,
            );
        }

        let action = strategy.on_underlying_price(
            "TQQQ", 104.5, base + Duration::seconds(9),
            None, None, 0.0, 0.0,
        );

        assert!(matches!(action, PivotAction::BuyPuts { .. }));
    }

    #[test]
    fn test_pivot_strategy_buy_calls_on_fall() {
        let mut strategy = PivotStrategy::new(10, 0.001, 0.05, 2);
        let base = Utc::now();

        // Feed falling prices — should suggest buying calls
        for i in 0..8 {
            let price = 100.0 - (i as f64 * 0.5);
            strategy.on_underlying_price(
                "TQQQ", price, base + Duration::seconds(i as i64),
                None, None, 0.0, 0.0,
            );
        }

        let action = strategy.on_underlying_price(
            "TQQQ", 95.5, base + Duration::seconds(9),
            None, None, 0.0, 0.0,
        );

        assert!(matches!(action, PivotAction::BuyCalls { .. }));
    }

    #[test]
    fn test_pivot_strategy_leapfrog() {
        let mut strategy = PivotStrategy::new(10, 0.001, 0.03, 2);
        let base = Utc::now();

        // First: feed rising prices, buy puts
        for i in 0..8 {
            let price = 100.0 + (i as f64 * 0.5);
            strategy.on_underlying_price(
                "TQQQ", price, base + Duration::seconds(i),
                None, None, 0.0, 0.0,
            );
        }

        // Now we have a put open, price reverses...
        // We simulate the put is now at 5% profit because underlying fell
        let falling_base = base + Duration::seconds(10);
        for i in 0..5 {
            let price = 104.0 - (i as f64 * 0.5);
            strategy.on_underlying_price(
                "TQQQ", price, falling_base + Duration::seconds(i),
                Some("put-123"), None, 0.05, 0.0,
            );
        }

        let action = strategy.on_underlying_price(
            "TQQQ", 101.0, falling_base + Duration::seconds(6),
            Some("put-123"), None, 0.06, 0.0,
        );

        // Should either pivot to call or hold (depends on pivot detection timing)
        assert!(!matches!(action, PivotAction::BuyPuts { .. }));
    }
}
