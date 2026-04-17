/// BOX Method Engine — 1-minute candle aggregation with 4-6 candle lookback.
///
/// Core concept:
///   - Aggregate incoming ticks/quotes into 1-minute OHLCV candles
///   - Maintain a sliding window of the last N candles (configurable 4-6)
///   - The BOX = {high: max(highs), low: min(lows)} of the window
///   - Entry signal: price at or below box_low (buy zone)
///   - Exit signal: price at or near box_high (sell zone)
///   - The box NEVER looks back more than 6 candles → ultra-short-term context
///
/// Why this works for scalping:
///   On volatile stocks/options, 1m candles capture the micro-trend.
///   We already KNOW where the recent high and low are. Buy near the low,
///   sell near the high. Get in and out as fast as possible.
use std::collections::VecDeque;

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};

/// A single 1-minute OHLCV candle.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OhlcvCandle {
    pub open: f64,
    pub high: f64,
    pub low: f64,
    pub close: f64,
    pub volume: u64,
    pub timestamp: DateTime<Utc>,
    pub tick_count: u32,
}

impl OhlcvCandle {
    /// Start a new candle with the first tick.
    pub fn new(price: f64, volume: u64, timestamp: DateTime<Utc>) -> Self {
        Self {
            open: price,
            high: price,
            low: price,
            close: price,
            volume,
            timestamp,
            tick_count: 1,
        }
    }

    /// Update the candle with a new tick.
    pub fn update(&mut self, price: f64, volume: u64) {
        if price > self.high {
            self.high = price;
        }
        if price < self.low {
            self.low = price;
        }
        self.close = price;
        self.volume += volume;
        self.tick_count += 1;
    }

    /// The range of this candle (high - low).
    pub fn range(&self) -> f64 {
        self.high - self.low
    }

    /// Whether this is a bullish candle (close > open).
    pub fn is_bullish(&self) -> bool {
        self.close > self.open
    }

    /// Body size (absolute difference between open and close).
    pub fn body(&self) -> f64 {
        (self.close - self.open).abs()
    }
}

/// Where the current price sits relative to the BOX.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub enum BoxZone {
    /// Price is at or below the box low — BUY ZONE
    BuyZone,
    /// Price is at or above the box high — SELL ZONE
    SellZone,
    /// Price is in the middle of the box — NEUTRAL
    Neutral,
    /// Price just broke above the box — BREAKOUT (momentum)
    Breakout,
    /// Price just broke below the box — BREAKDOWN (avoid)
    Breakdown,
}

/// The BOX method state for a single symbol.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CandleBox {
    /// Ring buffer of completed candles, max `lookback` entries.
    candles: VecDeque<OhlcvCandle>,
    /// The candle currently being built (not yet completed).
    current_candle: Option<OhlcvCandle>,
    /// Highest high across the lookback window.
    pub box_high: f64,
    /// Lowest low across the lookback window.
    pub box_low: f64,
    /// Box range = box_high - box_low.
    pub box_range: f64,
    /// Midpoint of the box.
    pub box_mid: f64,
    /// How many candles to look back (4-6).
    pub lookback: usize,
    /// Candle duration in seconds (60 for 1-minute).
    pub candle_duration_sec: u64,
    /// Symbol this box tracks.
    pub symbol: String,
    /// Volume of the most recent completed candle.
    pub last_candle_volume: u64,
    /// Average volume across all candles in the window.
    pub avg_window_volume: f64,
}

impl CandleBox {
    /// Create a new BOX tracker for a symbol.
    pub fn new(symbol: String, lookback: usize, candle_duration_sec: u64) -> Self {
        let lookback = lookback.clamp(4, 6);
        Self {
            candles: VecDeque::with_capacity(lookback + 1),
            current_candle: None,
            box_high: 0.0,
            box_low: f64::MAX,
            box_range: 0.0,
            box_mid: 0.0,
            lookback,
            candle_duration_sec,
            symbol,
            last_candle_volume: 0,
            avg_window_volume: 0.0,
        }
    }

    /// Feed a new price tick into the box engine.
    ///
    /// Returns `true` if a candle was completed (box was recalculated).
    pub fn tick(&mut self, price: f64, volume: u64, timestamp: DateTime<Utc>) -> bool {
        let mut candle_completed = false;

        match &mut self.current_candle {
            Some(candle) => {
                // Check if we've crossed into a new candle period
                let elapsed = (timestamp - candle.timestamp).num_seconds().unsigned_abs();
                if elapsed >= self.candle_duration_sec {
                    // Complete the current candle and start a new one
                    let completed = candle.clone();
                    self.push_candle(completed);
                    self.current_candle = Some(OhlcvCandle::new(price, volume, timestamp));
                    candle_completed = true;
                } else {
                    // Update the current candle
                    candle.update(price, volume);
                }
            }
            None => {
                // First tick ever — start the first candle
                self.current_candle = Some(OhlcvCandle::new(price, volume, timestamp));
            }
        }

        if candle_completed {
            self.recompute_box();
        }

        candle_completed
    }

    /// Push a completed candle into the ring buffer.
    fn push_candle(&mut self, candle: OhlcvCandle) {
        self.last_candle_volume = candle.volume;
        self.candles.push_back(candle);

        // Maintain sliding window size
        while self.candles.len() > self.lookback {
            self.candles.pop_front();
        }
    }

    /// Recompute box_high, box_low, box_range, box_mid from the candle window.
    fn recompute_box(&mut self) {
        if self.candles.is_empty() {
            return;
        }

        let mut high = f64::MIN;
        let mut low = f64::MAX;
        let mut total_volume: u64 = 0;

        for candle in &self.candles {
            if candle.high > high {
                high = candle.high;
            }
            if candle.low < low {
                low = candle.low;
            }
            total_volume += candle.volume;
        }

        self.box_high = high;
        self.box_low = low;
        self.box_range = high - low;
        self.box_mid = (high + low) / 2.0;
        self.avg_window_volume = total_volume as f64 / self.candles.len() as f64;
    }

    /// Determine which zone the current price is in relative to the box.
    ///
    /// `buy_zone_pct` — how close to box_low counts as "buy zone" (e.g., 0.10 = bottom 10%)
    /// `sell_zone_pct` — how close to box_high counts as "sell zone" (e.g., 0.10 = top 10%)
    pub fn zone(&self, price: f64, buy_zone_pct: f64, sell_zone_pct: f64) -> BoxZone {
        if self.box_range <= 0.0 || self.candles.len() < 2 {
            return BoxZone::Neutral;
        }

        // Price below the entire box
        if price < self.box_low {
            return BoxZone::Breakdown;
        }

        // Price above the entire box
        if price > self.box_high {
            return BoxZone::Breakout;
        }

        let position = (price - self.box_low) / self.box_range;

        if position <= buy_zone_pct {
            BoxZone::BuyZone
        } else if position >= (1.0 - sell_zone_pct) {
            BoxZone::SellZone
        } else {
            BoxZone::Neutral
        }
    }

    /// How many completed candles are in the window.
    pub fn candle_count(&self) -> usize {
        self.candles.len()
    }

    /// Whether we have enough candles to make meaningful decisions.
    pub fn is_ready(&self) -> bool {
        self.candles.len() >= 3 // Need at least 3 candles for a usable box
    }

    /// The percentage position of a price within the box (0.0 = at low, 1.0 = at high).
    pub fn box_position(&self, price: f64) -> f64 {
        if self.box_range <= 0.0 {
            return 0.5;
        }
        ((price - self.box_low) / self.box_range).clamp(0.0, 1.0)
    }

    /// Get the most recent N candles (newest first).
    pub fn recent_candles(&self, n: usize) -> Vec<&OhlcvCandle> {
        self.candles.iter().rev().take(n).collect()
    }

    /// Check if the most recent candles show a bullish pattern
    /// (last candle bullish and closed above the previous candle's close).
    pub fn is_bullish_sequence(&self) -> bool {
        if self.candles.len() < 2 {
            return false;
        }
        let last = &self.candles[self.candles.len() - 1];
        let prev = &self.candles[self.candles.len() - 2];
        last.is_bullish() && last.close > prev.close
    }

    /// Check if the most recent candles show increasing volume.
    pub fn is_volume_increasing(&self) -> bool {
        if self.candles.len() < 2 {
            return false;
        }
        let last = &self.candles[self.candles.len() - 1];
        last.volume as f64 > self.avg_window_volume * 1.2
    }

    /// Get the entry target price — near the bottom of the box.
    /// Returns None if the box isn't ready.
    pub fn entry_target(&self) -> Option<f64> {
        if !self.is_ready() {
            return None;
        }
        // Target: bottom 10% of the box
        Some(self.box_low + self.box_range * 0.05)
    }

    /// Get the exit target price — near the top of the box.
    /// Returns None if the box isn't ready.
    pub fn exit_target(&self) -> Option<f64> {
        if !self.is_ready() {
            return None;
        }
        // Target: top 5% of the box (leave a little room)
        Some(self.box_high - self.box_range * 0.03)
    }
}

/// Entry signal from the BOX method.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BoxEntrySignal {
    pub symbol: String,
    pub target_entry_price: f64,
    pub box_high: f64,
    pub box_low: f64,
    pub box_range: f64,
    pub expected_exit_price: f64,
    pub expected_profit_pct: f64,
    pub candle_count: usize,
    pub volume_increasing: bool,
    pub bullish_sequence: bool,
    pub timestamp: DateTime<Utc>,
}

/// Evaluate whether a BOX entry signal should be generated.
pub fn evaluate_box_entry(
    box_state: &CandleBox,
    current_price: f64,
    current_volume: u64,
) -> Option<BoxEntrySignal> {
    if !box_state.is_ready() {
        return None;
    }

    let zone = box_state.zone(current_price, 0.15, 0.15);

    // Only generate entry signals in the buy zone
    if zone != BoxZone::BuyZone {
        return None;
    }

    let entry_target = box_state.entry_target()?;
    let exit_target = box_state.exit_target()?;

    // The profit potential must be meaningful
    if exit_target <= entry_target {
        return None;
    }

    let expected_profit_pct = (exit_target - entry_target) / entry_target;

    // Require at least 1% expected profit for the scalp
    if expected_profit_pct < 0.01 {
        return None;
    }

    // Check volume confirmation
    let volume_increasing = current_volume as f64 > box_state.avg_window_volume * 1.2;

    Some(BoxEntrySignal {
        symbol: box_state.symbol.clone(),
        target_entry_price: entry_target,
        box_high: box_state.box_high,
        box_low: box_state.box_low,
        box_range: box_state.box_range,
        expected_exit_price: exit_target,
        expected_profit_pct,
        candle_count: box_state.candle_count(),
        volume_increasing,
        bullish_sequence: box_state.is_bullish_sequence(),
        timestamp: Utc::now(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::Duration;

    fn make_box() -> CandleBox {
        CandleBox::new("VIX260617C00065000".into(), 5, 60)
    }

    fn feed_candles(cb: &mut CandleBox, prices: &[(f64, f64, u64)]) {
        // Each tuple is (low, high, volume) — we simulate a candle
        let base_time = Utc::now() - Duration::minutes(prices.len() as i64 + 1);

        for (i, (low, high, vol)) in prices.iter().enumerate() {
            let t = base_time + Duration::minutes(i as i64);
            let mid = (*low + *high) / 2.0;

            // Open at mid
            cb.tick(mid, *vol / 4, t);
            // Tick the low
            cb.tick(*low, *vol / 4, t + Duration::seconds(15));
            // Tick the high
            cb.tick(*high, *vol / 4, t + Duration::seconds(30));
            // Close at mid + slight offset
            cb.tick(mid + 0.01, *vol / 4, t + Duration::seconds(59));

            // Force candle completion
            cb.tick(mid, 0, t + Duration::seconds(61));
        }
    }

    #[test]
    fn test_box_basic() {
        let mut cb = make_box();
        feed_candles(&mut cb, &[
            (1.00, 1.20, 1000),
            (0.95, 1.15, 1200),
            (1.05, 1.25, 800),
            (0.90, 1.10, 1500),
            (1.00, 1.30, 2000),
        ]);

        assert!(cb.is_ready());
        assert!(cb.box_high >= 1.25); // Should be at or near 1.30
        assert!(cb.box_low <= 0.95);  // Should be at or near 0.90
        assert!(cb.box_range > 0.0);
    }

    #[test]
    fn test_zone_detection() {
        let mut cb = make_box();
        cb.box_high = 1.30;
        cb.box_low = 0.90;
        cb.box_range = 0.40;
        cb.candles.push_back(OhlcvCandle::new(1.0, 100, Utc::now()));
        cb.candles.push_back(OhlcvCandle::new(1.0, 100, Utc::now()));
        cb.candles.push_back(OhlcvCandle::new(1.0, 100, Utc::now()));

        // Bottom 15% = 0.90 to 0.96
        assert_eq!(cb.zone(0.92, 0.15, 0.15), BoxZone::BuyZone);
        // Top 15% = 1.24 to 1.30
        assert_eq!(cb.zone(1.28, 0.15, 0.15), BoxZone::SellZone);
        // Middle
        assert_eq!(cb.zone(1.10, 0.15, 0.15), BoxZone::Neutral);
        // Below box
        assert_eq!(cb.zone(0.85, 0.15, 0.15), BoxZone::Breakdown);
        // Above box
        assert_eq!(cb.zone(1.35, 0.15, 0.15), BoxZone::Breakout);
    }

    #[test]
    fn test_entry_exit_targets() {
        let mut cb = CandleBox::new("TEST".into(), 5, 60);
        cb.box_high = 2.00;
        cb.box_low = 1.00;
        cb.box_range = 1.00;
        cb.candles.push_back(OhlcvCandle::new(1.5, 100, Utc::now()));
        cb.candles.push_back(OhlcvCandle::new(1.5, 100, Utc::now()));
        cb.candles.push_back(OhlcvCandle::new(1.5, 100, Utc::now()));

        let entry = cb.entry_target().unwrap();
        let exit = cb.exit_target().unwrap();

        // Entry should be near the bottom
        assert!(entry < 1.10);
        // Exit should be near the top
        assert!(exit > 1.90);
        // Exit > Entry
        assert!(exit > entry);
    }

    #[test]
    fn test_lookback_clamped() {
        // Should clamp to range 4-6
        let cb = CandleBox::new("TEST".into(), 2, 60);
        assert_eq!(cb.lookback, 4);

        let cb2 = CandleBox::new("TEST".into(), 10, 60);
        assert_eq!(cb2.lookback, 6);
    }
}
