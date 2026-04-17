/// Greeks Gate — options Greeks-based entry/exit filtering.
///
/// Uses Delta, Gamma, Theta, and Vega to determine:
///   1. Whether an option has the right profile for a scalp trade
///   2. How long we can hold before theta decay eats our edge
///   3. Whether gamma acceleration will work for or against us
///
/// Theta Decay Sliding Scale:
///   Tier 1 (0-15 min):  Pure scalp — theta is irrelevant, just need delta > 0.20
///   Tier 2 (15-60 min): Moderate hold — theta < -$0.03/contract, delta > 0.35
///   Tier 3 (60-120 min): Extended — theta hurting, need delta > 0.45 to offset
///   Tier 4 (120+ min):  EXIT — theta is eating us alive
///
/// Gamma Logic:
///   High gamma = delta changes fast = price moves fast
///   For scalps, we WANT high gamma because it means we can capture quick moves.
///   Low gamma = sluggish price action = bad for ultra-short scalps.
///
/// Delta Logic:
///   For calls: delta 0.25-0.55 is the sweet spot (OTM-to-ATM)
///   Too low delta = too far OTM, won't move enough
///   Too high delta = basically stock, no leverage
///
/// Black-Scholes approximation is used when live Greeks aren't available
/// (before IB data subscription is active).
use serde::{Deserialize, Serialize};

/// A snapshot of options Greeks at a point in time.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct GreeksSnapshot {
    /// Symbol this applies to.
    pub symbol: String,
    /// Delta: rate of change of option price per $1 move in underlying.
    /// Calls: 0 to +1, Puts: -1 to 0.
    pub delta: f64,
    /// Gamma: rate of change of delta per $1 move in underlying.
    /// Always positive. Higher = faster delta changes.
    pub gamma: f64,
    /// Theta: time decay per day (negative for long positions).
    /// e.g., -0.05 means the option loses $0.05/day from time decay.
    pub theta: f64,
    /// Vega: sensitivity to a 1% change in implied volatility.
    pub vega: f64,
    /// Implied volatility (as a decimal, e.g., 0.35 = 35%).
    pub iv: f64,
    /// Days to expiration.
    pub dte: f64,
    /// Whether these are live from broker or estimated locally.
    pub source: GreeksSource,
}

/// Where the Greeks data came from.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub enum GreeksSource {
    /// Live from IB or another broker.
    Live,
    /// Estimated using Black-Scholes approximation.
    Estimated,
    /// Stale (last known, may be outdated).
    Stale,
}

/// Theta tier — how tolerant we are of time decay based on hold duration.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ThetaTier {
    /// Human-readable name for this tier.
    pub name: String,
    /// Maximum hold time in minutes for this tier.
    pub max_hold_minutes: i64,
    /// Maximum acceptable theta decay (in $/contract/day).
    /// More negative = more decay. Set to f64::MIN for "any theta is fine".
    pub max_theta: f64,
    /// Minimum delta required at this tier.
    pub min_delta: f64,
    /// Minimum gamma required at this tier.
    pub min_gamma: f64,
}

/// The result of running the Greeks gate check.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub enum GreeksGateResult {
    /// Passes all checks — clear to trade.
    Pass {
        current_tier: String,
        remaining_tier_minutes: i64,
        edge_score: f64,
    },
    /// Fails one or more checks — do not enter.
    Fail {
        reasons: Vec<String>,
    },
    /// Mixed signals — proceed with caution (reduced size).
    Caution {
        warnings: Vec<String>,
        suggested_size_pct: f64,
    },
}

/// Configuration for the Greeks gate.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct GreeksGateConfig {
    /// Theta tiers (ordered by max_hold_minutes ascending).
    pub tiers: Vec<ThetaTier>,
    /// Delta sweet spot range (for calls, absolute value).
    pub delta_min: f64,
    pub delta_max: f64,
    /// Minimum gamma for entry.
    pub min_gamma_entry: f64,
    /// Maximum IV for entry (avoid buying into extreme vol crush).
    pub max_iv: f64,
    /// Minimum DTE (avoid 0DTE unless explicitly configured).
    pub min_dte: f64,
}

impl Default for GreeksGateConfig {
    fn default() -> Self {
        Self {
            tiers: vec![
                ThetaTier {
                    name: "Scalp".into(),
                    max_hold_minutes: 15,
                    max_theta: f64::MIN, // theta irrelevant for scalps
                    min_delta: 0.20,
                    min_gamma: 0.05,
                },
                ThetaTier {
                    name: "Short Hold".into(),
                    max_hold_minutes: 60,
                    max_theta: -0.03,
                    min_delta: 0.35,
                    min_gamma: 0.03,
                },
                ThetaTier {
                    name: "Extended".into(),
                    max_hold_minutes: 120,
                    max_theta: -0.01,
                    min_delta: 0.45,
                    min_gamma: 0.02,
                },
            ],
            delta_min: 0.25,
            delta_max: 0.55,
            min_gamma_entry: 0.03,
            max_iv: 1.50,  // 150% IV cap
            min_dte: 0.5,  // At least half a day
        }
    }
}

/// The main Greeks gate evaluator.
pub struct GreeksGate {
    pub config: GreeksGateConfig,
}

impl GreeksGate {
    pub fn new(config: GreeksGateConfig) -> Self {
        Self { config }
    }

    pub fn with_defaults() -> Self {
        Self {
            config: GreeksGateConfig::default(),
        }
    }

    /// Evaluate whether a Greeks snapshot passes the entry gate.
    ///
    /// Call this BEFORE placing an order. Returns Pass/Fail/Caution.
    pub fn evaluate_entry(&self, greeks: &GreeksSnapshot) -> GreeksGateResult {
        let mut fail_reasons = Vec::new();
        let mut warnings = Vec::new();

        let abs_delta = greeks.delta.abs();

        // ── Delta check ─────────────────────────────────────────
        if abs_delta < self.config.delta_min {
            fail_reasons.push(format!(
                "Delta too low: {:.3} < {:.3} min — option won't move enough",
                abs_delta, self.config.delta_min
            ));
        } else if abs_delta > self.config.delta_max {
            warnings.push(format!(
                "Delta high: {:.3} > {:.3} max — deep ITM, less leverage",
                abs_delta, self.config.delta_max
            ));
        }

        // ── Gamma check ─────────────────────────────────────────
        if greeks.gamma < self.config.min_gamma_entry {
            fail_reasons.push(format!(
                "Gamma too low: {:.4} < {:.4} min — price action will be sluggish",
                greeks.gamma, self.config.min_gamma_entry
            ));
        }

        // ── IV check ────────────────────────────────────────────
        if greeks.iv > self.config.max_iv {
            warnings.push(format!(
                "IV extremely high: {:.1}% > {:.1}% max — vol crush risk",
                greeks.iv * 100.0,
                self.config.max_iv * 100.0
            ));
        }

        // ── DTE check ───────────────────────────────────────────
        if greeks.dte < self.config.min_dte {
            warnings.push(format!(
                "Low DTE: {:.1} days — theta decay accelerating rapidly",
                greeks.dte
            ));
        }

        // ── Theta sanity ────────────────────────────────────────
        // For tier 1 (scalp), we don't care about theta
        // But if theta is catastrophically negative, warn
        if greeks.theta < -0.20 {
            warnings.push(format!(
                "Extreme theta decay: ${:.4}/day — short hold window only",
                greeks.theta
            ));
        }

        // ── Result ──────────────────────────────────────────────
        if !fail_reasons.is_empty() {
            return GreeksGateResult::Fail {
                reasons: fail_reasons,
            };
        }

        if !warnings.is_empty() {
            return GreeksGateResult::Caution {
                warnings,
                suggested_size_pct: 0.5, // Half size when cautious
            };
        }

        // Calculate edge score (higher = better opportunity)
        let edge_score = compute_edge_score(greeks);

        GreeksGateResult::Pass {
            current_tier: self.current_tier_name(0),
            remaining_tier_minutes: self.config.tiers[0].max_hold_minutes,
            edge_score,
        }
    }

    /// Evaluate whether a position should exit based on current Greeks
    /// and how long it's been held.
    ///
    /// Returns `true` if the Greeks say "get out NOW".
    pub fn should_exit(
        &self,
        greeks: &GreeksSnapshot,
        hold_minutes: i64,
    ) -> (bool, String) {
        // Find which tier we're in based on hold time
        let tier = self.tier_for_hold_time(hold_minutes);

        match tier {
            Some(t) => {
                let abs_delta = greeks.delta.abs();

                // Check if theta exceeds tier tolerance
                if t.max_theta > f64::MIN && greeks.theta < t.max_theta {
                    return (
                        true,
                        format!(
                            "Theta decay exceeded tier '{}' tolerance: {:.4} < {:.4}",
                            t.name, greeks.theta, t.max_theta
                        ),
                    );
                }

                // Check if delta dropped below tier minimum
                if abs_delta < t.min_delta {
                    return (
                        true,
                        format!(
                            "Delta below tier '{}' minimum: {:.3} < {:.3} — losing directional exposure",
                            t.name, abs_delta, t.min_delta
                        ),
                    );
                }

                // Check if gamma collapsed
                if greeks.gamma < t.min_gamma {
                    return (
                        true,
                        format!(
                            "Gamma below tier '{}' minimum: {:.4} < {:.4} — price action dying",
                            t.name, greeks.gamma, t.min_gamma
                        ),
                    );
                }

                (false, format!("Holding in tier '{}' — Greeks OK", t.name))
            }
            None => {
                // Beyond all tiers — forced exit
                (
                    true,
                    format!(
                        "Hold time {}min exceeds maximum tier — forced exit",
                        hold_minutes
                    ),
                )
            }
        }
    }

    /// Given hold time in minutes, determine which tier we're in.
    fn tier_for_hold_time(&self, hold_minutes: i64) -> Option<&ThetaTier> {
        // Tiers are ordered by max_hold_minutes ascending
        for tier in &self.config.tiers {
            if hold_minutes <= tier.max_hold_minutes {
                return Some(tier);
            }
        }
        None // Beyond all tiers
    }

    /// Get the tier name for a given hold time.
    fn current_tier_name(&self, hold_minutes: i64) -> String {
        self.tier_for_hold_time(hold_minutes)
            .map(|t| t.name.clone())
            .unwrap_or_else(|| "EXPIRED".into())
    }

    /// Calculate how many minutes remain before theta becomes a problem.
    pub fn minutes_until_theta_pressure(
        &self,
        greeks: &GreeksSnapshot,
        hold_minutes: i64,
    ) -> i64 {
        for tier in &self.config.tiers {
            if hold_minutes <= tier.max_hold_minutes {
                if tier.max_theta > f64::MIN && greeks.theta < tier.max_theta {
                    return 0; // Already under pressure
                }
                return tier.max_hold_minutes - hold_minutes;
            }
        }
        0 // Beyond all tiers
    }
}

/// Compute an "edge score" from Greeks — higher = better scalp opportunity.
///
/// Factors:
///   - High gamma (fast price moves) → good
///   - Moderate delta (0.30-0.50 sweet spot) → good
///   - Low theta (slow decay) → good for longer holds
///   - Reasonable IV (not at extremes) → good
fn compute_edge_score(greeks: &GreeksSnapshot) -> f64 {
    let abs_delta = greeks.delta.abs();

    // Delta score: peaks at ~0.40 (optimal leverage)
    let delta_score = if abs_delta >= 0.30 && abs_delta <= 0.50 {
        1.0
    } else if abs_delta >= 0.20 && abs_delta <= 0.60 {
        0.7
    } else {
        0.3
    };

    // Gamma score: higher is better for scalps
    let gamma_score = (greeks.gamma * 10.0).min(1.0);

    // Theta score: less negative is better (inverted)
    let theta_score = if greeks.theta > -0.01 {
        1.0
    } else if greeks.theta > -0.05 {
        0.7
    } else if greeks.theta > -0.15 {
        0.4
    } else {
        0.1
    };

    // IV score: moderate IV is best
    let iv_score = if greeks.iv >= 0.20 && greeks.iv <= 0.60 {
        1.0
    } else if greeks.iv >= 0.10 && greeks.iv <= 1.00 {
        0.6
    } else {
        0.3
    };

    // Weighted combination
    (delta_score * 0.30 + gamma_score * 0.35 + theta_score * 0.20 + iv_score * 0.15) * 100.0
}

/// Simple Black-Scholes delta approximation for when live Greeks aren't available.
///
/// This is a rough approximation using the moneyness and time to expiration.
/// It WILL be replaced by live IB Greeks when the data subscription is active.
pub fn estimate_delta(
    underlying_price: f64,
    strike_price: f64,
    dte_days: f64,
    iv: f64,
    is_call: bool,
) -> f64 {
    if underlying_price <= 0.0 || strike_price <= 0.0 || dte_days <= 0.0 || iv <= 0.0 {
        return if is_call { 0.5 } else { -0.5 };
    }

    let t = dte_days / 365.0;
    let moneyness = (underlying_price / strike_price).ln();
    let vol_sqrt_t = iv * t.sqrt();

    if vol_sqrt_t <= 0.0 {
        return if is_call { 0.5 } else { -0.5 };
    }

    // d1 approximation (simplified, no risk-free rate)
    let d1 = (moneyness + 0.5 * iv * iv * t) / vol_sqrt_t;

    // Normal CDF approximation (Abramowitz and Stegun)
    let nd1 = normal_cdf(d1);

    if is_call {
        nd1
    } else {
        nd1 - 1.0
    }
}

/// Estimate gamma from Black-Scholes.
pub fn estimate_gamma(
    underlying_price: f64,
    strike_price: f64,
    dte_days: f64,
    iv: f64,
) -> f64 {
    if underlying_price <= 0.0 || strike_price <= 0.0 || dte_days <= 0.0 || iv <= 0.0 {
        return 0.0;
    }

    let t = dte_days / 365.0;
    let moneyness = (underlying_price / strike_price).ln();
    let vol_sqrt_t = iv * t.sqrt();

    if vol_sqrt_t <= 0.0 {
        return 0.0;
    }

    let d1 = (moneyness + 0.5 * iv * iv * t) / vol_sqrt_t;

    // N'(d1) — standard normal density
    let nd1_prime = normal_pdf(d1);

    nd1_prime / (underlying_price * vol_sqrt_t)
}

/// Estimate theta from Black-Scholes (daily, for a call).
pub fn estimate_theta(
    underlying_price: f64,
    strike_price: f64,
    dte_days: f64,
    iv: f64,
    is_call: bool,
) -> f64 {
    if underlying_price <= 0.0 || strike_price <= 0.0 || dte_days <= 0.0 || iv <= 0.0 {
        return 0.0;
    }

    let t = dte_days / 365.0;
    let moneyness = (underlying_price / strike_price).ln();
    let vol_sqrt_t = iv * t.sqrt();

    if vol_sqrt_t <= 0.0 {
        return 0.0;
    }

    let d1 = (moneyness + 0.5 * iv * iv * t) / vol_sqrt_t;
    let nd1_prime = normal_pdf(d1);

    // Theta (per day) — simplified (no risk-free rate)
    let theta_per_year = -(underlying_price * nd1_prime * iv) / (2.0 * t.sqrt());
    let _ = is_call; // Both call and put have same time-decay component in simplified model

    theta_per_year / 365.0 // Convert to per-day
}

/// Build a full GreeksSnapshot using Black-Scholes estimates.
pub fn estimate_greeks(
    symbol: &str,
    underlying_price: f64,
    strike_price: f64,
    dte_days: f64,
    iv: f64,
    is_call: bool,
) -> GreeksSnapshot {
    GreeksSnapshot {
        symbol: symbol.to_string(),
        delta: estimate_delta(underlying_price, strike_price, dte_days, iv, is_call),
        gamma: estimate_gamma(underlying_price, strike_price, dte_days, iv),
        theta: estimate_theta(underlying_price, strike_price, dte_days, iv, is_call),
        vega: 0.01 * underlying_price * dte_days.sqrt() / 365.0_f64.sqrt(), // rough estimate
        iv,
        dte: dte_days,
        source: GreeksSource::Estimated,
    }
}

// ── Math helpers ────────────────────────────────────────────────

/// Standard normal CDF approximation (Abramowitz & Stegun 26.2.17).
fn normal_cdf(x: f64) -> f64 {
    let a1 = 0.254829592;
    let a2 = -0.284496736;
    let a3 = 1.421413741;
    let a4 = -1.453152027;
    let a5 = 1.061405429;
    let p = 0.3275911;

    let sign = if x < 0.0 { -1.0 } else { 1.0 };
    let x_abs = x.abs();
    let t = 1.0 / (1.0 + p * x_abs);
    let y = 1.0 - (((((a5 * t + a4) * t) + a3) * t + a2) * t + a1) * t * (-x_abs * x_abs / 2.0).exp();

    0.5 * (1.0 + sign * y)
}

/// Standard normal PDF.
fn normal_pdf(x: f64) -> f64 {
    (-x * x / 2.0).exp() / (2.0 * std::f64::consts::PI).sqrt()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn make_greeks_call() -> GreeksSnapshot {
        GreeksSnapshot {
            symbol: "TQQQ260417C00050000".into(),
            delta: 0.40,
            gamma: 0.08,
            theta: -0.03,
            vega: 0.12,
            iv: 0.35,
            dte: 30.0,
            source: GreeksSource::Estimated,
        }
    }

    #[test]
    fn test_entry_gate_pass() {
        let gate = GreeksGate::with_defaults();
        let greeks = make_greeks_call();
        let result = gate.evaluate_entry(&greeks);
        assert!(matches!(result, GreeksGateResult::Pass { .. }));
    }

    #[test]
    fn test_entry_gate_fail_low_delta() {
        let gate = GreeksGate::with_defaults();
        let mut greeks = make_greeks_call();
        greeks.delta = 0.05; // Way too low
        let result = gate.evaluate_entry(&greeks);
        assert!(matches!(result, GreeksGateResult::Fail { .. }));
    }

    #[test]
    fn test_entry_gate_fail_low_gamma() {
        let gate = GreeksGate::with_defaults();
        let mut greeks = make_greeks_call();
        greeks.gamma = 0.001; // Way too low
        let result = gate.evaluate_entry(&greeks);
        assert!(matches!(result, GreeksGateResult::Fail { .. }));
    }

    #[test]
    fn test_exit_tier1_hold() {
        let gate = GreeksGate::with_defaults();
        let greeks = make_greeks_call();
        // Holding for 5 minutes — well within Tier 1 (scalp)
        let (should_exit, _reason) = gate.should_exit(&greeks, 5);
        assert!(!should_exit);
    }

    #[test]
    fn test_exit_tier2_theta_pressure() {
        let gate = GreeksGate::with_defaults();
        let mut greeks = make_greeks_call();
        greeks.theta = -0.10; // Heavy theta
        greeks.delta = 0.30; // Below tier 2 minimum of 0.35
        // Holding for 30 minutes — in Tier 2
        let (should_exit, _reason) = gate.should_exit(&greeks, 30);
        assert!(should_exit);
    }

    #[test]
    fn test_exit_beyond_all_tiers() {
        let gate = GreeksGate::with_defaults();
        let greeks = make_greeks_call();
        // Holding for 200 minutes — beyond all tiers
        let (should_exit, reason) = gate.should_exit(&greeks, 200);
        assert!(should_exit);
        assert!(reason.contains("forced exit"));
    }

    #[test]
    fn test_bs_delta_atm() {
        // ATM call with 30 DTE and 35% IV should have delta ~0.50-0.55
        let delta = estimate_delta(100.0, 100.0, 30.0, 0.35, true);
        assert!(delta > 0.45 && delta < 0.60, "ATM delta should be ~0.50, got {}", delta);
    }

    #[test]
    fn test_bs_delta_otm() {
        // OTM call: underlying at 100, strike at 120
        let delta = estimate_delta(100.0, 120.0, 30.0, 0.35, true);
        assert!(delta > 0.0 && delta < 0.35, "OTM delta should be low, got {}", delta);
    }

    #[test]
    fn test_bs_delta_put() {
        // ATM put should have negative delta
        let delta = estimate_delta(100.0, 100.0, 30.0, 0.35, false);
        assert!(delta < 0.0 && delta > -0.60, "Put delta should be ~-0.50, got {}", delta);
    }

    #[test]
    fn test_edge_score() {
        let good_greeks = make_greeks_call(); // delta=0.40, gamma=0.08, theta=-0.03
        let score = compute_edge_score(&good_greeks);
        assert!(score > 50.0, "Good Greeks should score high, got {}", score);
    }

    #[test]
    fn test_theta_minutes_remaining() {
        let gate = GreeksGate::with_defaults();
        let greeks = make_greeks_call();

        // At 0 minutes hold — should have 15 minutes until pressure (tier 1 = 15 min)
        let remaining = gate.minutes_until_theta_pressure(&greeks, 0);
        assert_eq!(remaining, 15);

        // At 10 minutes — should have 5 minutes remaining in tier 1
        let remaining = gate.minutes_until_theta_pressure(&greeks, 10);
        assert_eq!(remaining, 5);
    }
}
