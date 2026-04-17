/// Volume Bubble Detector — detects sudden spikes in volume and open interest.
///
/// A "volume bubble" is when trading activity suddenly spikes far above
/// recent averages. This signals institutional hedging, large block orders,
/// or a rush into specific strikes.
///
/// Real example from the user:
///   VIX June 17th $65 Calls had 250K+ open interest on a single strike,
///   dwarfing all other VIX options. THAT is a bubble we want to catch.
///
/// Detection methods:
///   1. Volume ratio: current volume / rolling average > threshold (e.g., 3x)
///   2. O/I spike: open interest change > threshold in a short window
///   3. Bid/Ask size explosion: sudden jump in quoted sizes
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, VecDeque};

/// A snapshot of volume/OI for one symbol at one point in time.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct VolumeSnapshot {
    pub symbol: String,
    pub traded_volume: u64,
    pub open_interest: u64,
    pub bid_size: u32,
    pub ask_size: u32,
    pub timestamp: DateTime<Utc>,
}

/// The result of a bubble detection check.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct VolumeBubble {
    pub symbol: String,
    /// Current traded volume in the detection window.
    pub current_volume: u64,
    /// Rolling average volume (over the lookback window).
    pub avg_volume: f64,
    /// Ratio of current to average — >1 means above average.
    pub volume_ratio: f64,
    /// Current open interest.
    pub open_interest: u64,
    /// Change in open interest since tracking started (%).
    pub oi_change_pct: f64,
    /// Whether this qualifies as a "bubble" (ratio > threshold).
    pub is_bubble: bool,
    /// Bubble intensity: how many multiples above average.
    pub intensity: BubbleIntensity,
    /// Combined bid+ask size (liquidity indicator).
    pub total_quoted_size: u32,
    /// Timestamp of detection.
    pub detected_at: DateTime<Utc>,
}

/// How intense the volume bubble is.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub enum BubbleIntensity {
    /// Normal volume — nothing special.
    Normal,
    /// Elevated (1.5x-3x average) — worth watching.
    Elevated,
    /// Hot (3x-5x average) — likely institutional activity.
    Hot,
    /// Explosive (5x-10x average) — major hedging/block order.
    Explosive,
    /// Parabolic (10x+ average) — rare event, all hands on deck.
    Parabolic,
}

impl BubbleIntensity {
    pub fn from_ratio(ratio: f64) -> Self {
        if ratio >= 10.0 {
            Self::Parabolic
        } else if ratio >= 5.0 {
            Self::Explosive
        } else if ratio >= 3.0 {
            Self::Hot
        } else if ratio >= 1.5 {
            Self::Elevated
        } else {
            Self::Normal
        }
    }

    /// Whether this intensity level is worth acting on.
    pub fn is_actionable(&self) -> bool {
        matches!(self, Self::Hot | Self::Explosive | Self::Parabolic)
    }
}

/// Volume tracking state for a single symbol.
#[derive(Debug, Clone)]
struct SymbolVolumeTracker {
    /// Window of recent volume snapshots.
    snapshots: VecDeque<VolumeSnapshot>,
    /// Rolling sum of volumes in the window.
    rolling_volume_sum: u64,
    /// The first O/I reading we saw (for computing change).
    baseline_oi: u64,
    /// Max window size.
    max_snapshots: usize,
}

impl SymbolVolumeTracker {
    fn new(max_snapshots: usize) -> Self {
        Self {
            snapshots: VecDeque::with_capacity(max_snapshots + 1),
            rolling_volume_sum: 0,
            baseline_oi: 0,
            max_snapshots,
        }
    }

    fn push(&mut self, snapshot: VolumeSnapshot) {
        if self.baseline_oi == 0 && snapshot.open_interest > 0 {
            self.baseline_oi = snapshot.open_interest;
        }

        self.rolling_volume_sum += snapshot.traded_volume;
        self.snapshots.push_back(snapshot);

        // Evict old snapshots
        while self.snapshots.len() > self.max_snapshots {
            if let Some(old) = self.snapshots.pop_front() {
                self.rolling_volume_sum = self.rolling_volume_sum.saturating_sub(old.traded_volume);
            }
        }
    }

    fn avg_volume(&self) -> f64 {
        if self.snapshots.is_empty() {
            return 0.0;
        }
        self.rolling_volume_sum as f64 / self.snapshots.len() as f64
    }

    fn latest(&self) -> Option<&VolumeSnapshot> {
        self.snapshots.back()
    }

    fn oi_change_pct(&self) -> f64 {
        if self.baseline_oi == 0 {
            return 0.0;
        }
        if let Some(latest) = self.latest() {
            ((latest.open_interest as f64 - self.baseline_oi as f64) / self.baseline_oi as f64) * 100.0
        } else {
            0.0
        }
    }

    fn snapshot_count(&self) -> usize {
        self.snapshots.len()
    }
}

/// The main volume bubble detector — tracks multiple symbols simultaneously.
#[derive(Debug)]
pub struct VolumeDetector {
    /// Per-symbol volume trackers.
    trackers: HashMap<String, SymbolVolumeTracker>,
    /// Minimum volume ratio to declare a "bubble" (e.g., 3.0 = 3x average).
    pub bubble_threshold: f64,
    /// Minimum open interest to consider a symbol "interesting".
    pub min_open_interest: u64,
    /// How many snapshots to keep per symbol.
    window_size: usize,
    /// Minimum snapshots before we start detecting (avoid false positives on startup).
    min_snapshots: usize,
}

impl VolumeDetector {
    /// Create a new volume detector.
    ///
    /// `bubble_threshold` — volume ratio to declare a bubble (default: 3.0)
    /// `min_open_interest` — minimum O/I to track (default: 100)
    /// `window_size` — how many snapshots to keep (default: 30 = ~30 minutes at 1/min)
    pub fn new(bubble_threshold: f64, min_open_interest: u64, window_size: usize) -> Self {
        Self {
            trackers: HashMap::new(),
            bubble_threshold,
            min_open_interest,
            window_size,
            min_snapshots: 5, // Need at least 5 readings for a meaningful average
        }
    }

    /// Feed a new volume snapshot for a symbol.
    /// Returns a bubble detection result if the symbol has enough history.
    pub fn update(&mut self, snapshot: VolumeSnapshot) -> Option<VolumeBubble> {
        let symbol = snapshot.symbol.clone();

        let tracker = self
            .trackers
            .entry(symbol.clone())
            .or_insert_with(|| SymbolVolumeTracker::new(self.window_size));

        // Record the snapshot
        let current_volume = snapshot.traded_volume;
        let current_oi = snapshot.open_interest;
        let total_quoted_size = snapshot.bid_size + snapshot.ask_size;
        tracker.push(snapshot);

        // Need enough data to compute a meaningful average
        if tracker.snapshot_count() < self.min_snapshots {
            return None;
        }

        // Skip low O/I symbols — not worth tracking
        if current_oi < self.min_open_interest {
            return None;
        }

        let avg_volume = tracker.avg_volume();
        let volume_ratio = if avg_volume > 0.0 {
            current_volume as f64 / avg_volume
        } else {
            0.0
        };

        let oi_change_pct = tracker.oi_change_pct();
        let intensity = BubbleIntensity::from_ratio(volume_ratio);
        let is_bubble = volume_ratio >= self.bubble_threshold;

        Some(VolumeBubble {
            symbol,
            current_volume,
            avg_volume,
            volume_ratio,
            open_interest: current_oi,
            oi_change_pct,
            is_bubble,
            intensity,
            total_quoted_size,
            detected_at: Utc::now(),
        })
    }

    /// Check if a specific symbol currently has an active bubble.
    pub fn has_bubble(&self, symbol: &str) -> bool {
        if let Some(tracker) = self.trackers.get(symbol) {
            if tracker.snapshot_count() < self.min_snapshots {
                return false;
            }
            let avg = tracker.avg_volume();
            if avg <= 0.0 {
                return false;
            }
            if let Some(latest) = tracker.latest() {
                let ratio = latest.traded_volume as f64 / avg;
                return ratio >= self.bubble_threshold;
            }
        }
        false
    }

    /// Get all symbols that currently have active bubbles.
    pub fn active_bubbles(&self) -> Vec<String> {
        self.trackers
            .keys()
            .filter(|sym| self.has_bubble(sym))
            .cloned()
            .collect()
    }

    /// Get the current volume ratio for a symbol (0.0 if not tracked).
    pub fn volume_ratio(&self, symbol: &str) -> f64 {
        if let Some(tracker) = self.trackers.get(symbol) {
            let avg = tracker.avg_volume();
            if avg <= 0.0 {
                return 0.0;
            }
            if let Some(latest) = tracker.latest() {
                return latest.traded_volume as f64 / avg;
            }
        }
        0.0
    }

    /// Get the open interest for a symbol.
    pub fn open_interest(&self, symbol: &str) -> u64 {
        self.trackers
            .get(symbol)
            .and_then(|t| t.latest())
            .map(|s| s.open_interest)
            .unwrap_or(0)
    }

    /// Remove tracking for symbols that haven't been updated recently.
    /// Call periodically to prevent memory growth.
    pub fn prune_stale(&mut self, max_age_seconds: i64) {
        let now = Utc::now();
        self.trackers.retain(|_, tracker| {
            if let Some(latest) = tracker.latest() {
                (now - latest.timestamp).num_seconds() < max_age_seconds
            } else {
                false
            }
        });
    }

    /// How many symbols are being tracked.
    pub fn tracked_symbols(&self) -> usize {
        self.trackers.len()
    }
}

/// Detect if a single O/I reading is a "VIX-class" mega-interest strike.
///
/// The user observed 250K+ O/I on a single VIX call strike,
/// dwarfing all other strikes. This function identifies those outliers.
pub fn is_mega_oi_strike(
    open_interest: u64,
    threshold: u64,  // e.g., 100_000 for 100K
) -> bool {
    open_interest >= threshold
}

/// Given a list of strikes with their O/I, find the "bubble" strikes
/// that have disproportionately high interest.
pub fn find_oi_outlier_strikes(
    strikes: &[(String, u64)],  // (symbol, open_interest)
    outlier_multiplier: f64,     // e.g., 3.0 = 3x the median
) -> Vec<(String, u64, f64)> {
    if strikes.is_empty() {
        return vec![];
    }

    // Compute median O/I
    let mut ois: Vec<u64> = strikes.iter().map(|(_, oi)| *oi).collect();
    ois.sort_unstable();
    let median = ois[ois.len() / 2];

    if median == 0 {
        // If median is 0, just return anything above 1000
        return strikes
            .iter()
            .filter(|(_, oi)| *oi > 1000)
            .map(|(sym, oi)| (sym.clone(), *oi, *oi as f64))
            .collect();
    }

    let threshold = median as f64 * outlier_multiplier;

    strikes
        .iter()
        .filter(|(_, oi)| *oi as f64 >= threshold)
        .map(|(sym, oi)| {
            let ratio = *oi as f64 / median as f64;
            (sym.clone(), *oi, ratio)
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn make_snapshot(symbol: &str, volume: u64, oi: u64) -> VolumeSnapshot {
        VolumeSnapshot {
            symbol: symbol.to_string(),
            traded_volume: volume,
            open_interest: oi,
            bid_size: 50,
            ask_size: 100,
            timestamp: Utc::now(),
        }
    }

    #[test]
    fn test_bubble_detection() {
        let mut detector = VolumeDetector::new(3.0, 100, 30);

        // Feed 10 normal-volume snapshots
        for _ in 0..10 {
            detector.update(make_snapshot("VIX260617C00065000", 100, 250_000));
        }

        // Now feed a massive volume spike
        let result = detector.update(make_snapshot("VIX260617C00065000", 500, 250_000));
        let bubble = result.unwrap();

        assert!(bubble.is_bubble, "500 volume vs ~100 avg should be a bubble");
        assert!(bubble.volume_ratio > 3.0);
        assert!(matches!(bubble.intensity, BubbleIntensity::Hot | BubbleIntensity::Explosive));
    }

    #[test]
    fn test_no_bubble_normal_volume() {
        let mut detector = VolumeDetector::new(3.0, 100, 30);

        for _ in 0..10 {
            detector.update(make_snapshot("SPY260617P00420000", 100, 50_000));
        }

        let result = detector.update(make_snapshot("SPY260617P00420000", 120, 50_000));
        let bubble = result.unwrap();

        assert!(!bubble.is_bubble, "120 vs 100 avg should not be a bubble");
        assert!(matches!(bubble.intensity, BubbleIntensity::Elevated | BubbleIntensity::Normal));
    }

    #[test]
    fn test_min_oi_filter() {
        let mut detector = VolumeDetector::new(3.0, 1000, 30);

        // Low O/I — should not generate a result even with huge volume
        for _ in 0..10 {
            let result = detector.update(make_snapshot("JUNK260617C00001000", 1000, 50));
            assert!(result.is_none());
        }
    }

    #[test]
    fn test_intensity_levels() {
        assert!(matches!(BubbleIntensity::from_ratio(0.5), BubbleIntensity::Normal));
        assert!(matches!(BubbleIntensity::from_ratio(1.8), BubbleIntensity::Elevated));
        assert!(matches!(BubbleIntensity::from_ratio(4.0), BubbleIntensity::Hot));
        assert!(matches!(BubbleIntensity::from_ratio(7.0), BubbleIntensity::Explosive));
        assert!(matches!(BubbleIntensity::from_ratio(15.0), BubbleIntensity::Parabolic));
    }

    #[test]
    fn test_mega_oi_strike() {
        assert!(is_mega_oi_strike(250_000, 100_000));
        assert!(!is_mega_oi_strike(50_000, 100_000));
    }

    #[test]
    fn test_oi_outlier_detection() {
        let strikes = vec![
            ("VIX260617C00060000".into(), 5_000u64),
            ("VIX260617C00065000".into(), 250_000),  // ← massive outlier
            ("VIX260617C00070000".into(), 3_000),
            ("VIX260617C00075000".into(), 2_000),
            ("VIX260617C00080000".into(), 1_500),
        ];

        let outliers = find_oi_outlier_strikes(&strikes, 3.0);

        // The $65 strike should be the clear outlier
        assert!(!outliers.is_empty());
        assert!(outliers.iter().any(|(sym, _, _)| sym == "VIX260617C00065000"));
    }
}
