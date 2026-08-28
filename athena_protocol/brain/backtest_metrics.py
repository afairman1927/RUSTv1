"""
Backtest Metrics -- the numbers the validation funnel filters on.
=================================================================
backtest_engine.run_backtest() returns win rate / profit factor / PnL but
neither Sharpe nor max drawdown -- so the two headline filters of a
walk-forward gauntlet (OOS Sharpe floor, max-DD cap) were previously
impossible to even express. This module adds them, stdlib-only, as pure
functions over the engine's trade dicts.

Also home to the multiple-testing math (Bailey & Lopez de Prado deflated
Sharpe) used by validation_funnel.py: after trying N configurations, the
best in-sample Sharpe is inflated by selection; DSR asks whether the
observed Sharpe clears the expected maximum of N noise strategies.

All functions accept the engine's trade dicts (asdict(VixTrade)) whether
timestamps are datetimes (in-process) or ISO strings (loaded from JSON).

Usage:
    from backtest_metrics import summarize_trades, deflated_sharpe_prob
    m = summarize_trades(results["trades"], commission_per_contract=1.0,
                         starting_cash=10_000.0)
    python backtest_metrics.py --self-test
"""
from __future__ import annotations

import math
import sys
from datetime import datetime, date, timedelta
from typing import Dict, List, Optional, Sequence, Tuple

TRADING_DAYS_PER_YEAR = 252
EULER_GAMMA = 0.5772156649015329


# ---------------------------------------------------------------------------
# Trade-dict plumbing
# ---------------------------------------------------------------------------
def _ts(v) -> Optional[datetime]:
    if isinstance(v, datetime):
        return v
    if isinstance(v, str):
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def net_trade_pnls(trades: Sequence[dict],
                   commission_per_contract: float = 1.0) -> List[float]:
    """Net P&L per CLOSED trade, in entry-time order.
    (exit_premium - entry_premium) * 100 * qty  -  commission * 2 * qty.
    Open trades (no exit_premium) are skipped."""
    rows: List[Tuple[datetime, float]] = []
    for t in trades:
        if t.get("exit_premium") is None:
            continue
        qty = int(t.get("quantity", 1) or 1)
        gross = (float(t["exit_premium"]) - float(t["entry_premium"])) * 100.0 * qty
        net = gross - commission_per_contract * 2.0 * qty
        et = _ts(t.get("entry_time")) or datetime.min
        rows.append((et, net))
    rows.sort(key=lambda r: r[0])
    return [pnl for _, pnl in rows]


def equity_path(pnls: Sequence[float], starting_cash: float) -> List[float]:
    """Cumulative equity after each trade, starting at starting_cash."""
    path, eq = [], starting_cash
    for p in pnls:
        eq += p
        path.append(eq)
    return path


def max_drawdown_pct(path: Sequence[float], starting_cash: float) -> float:
    """Largest peak-to-trough drop as % of the running peak (>= 0).
    The pre-trade starting equity counts as the initial peak."""
    peak = starting_cash
    worst = 0.0
    for eq in path:
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = (peak - eq) / peak * 100.0
            if dd > worst:
                worst = dd
    return worst


def daily_pnl_series(trades: Sequence[dict],
                     commission_per_contract: float,
                     window_start: Optional[date] = None,
                     window_end: Optional[date] = None) -> List[float]:
    """Net P&L per BUSINESS day (Mon-Fri), zero-filled across the window so
    flat days count -- Sharpe on trade-days-only overstates consistency."""
    by_day: Dict[date, float] = {}
    for t in trades:
        if t.get("exit_premium") is None:
            continue
        ts = _ts(t.get("exit_time"))
        if ts is None:
            continue
        qty = int(t.get("quantity", 1) or 1)
        gross = (float(t["exit_premium"]) - float(t["entry_premium"])) * 100.0 * qty
        net = gross - commission_per_contract * 2.0 * qty
        by_day[ts.date()] = by_day.get(ts.date(), 0.0) + net
    if not by_day and (window_start is None or window_end is None):
        return []
    lo = window_start or min(by_day)
    hi = window_end or max(by_day)
    out, d = [], lo
    while d <= hi:
        if d.weekday() < 5:
            out.append(by_day.get(d, 0.0))
        d += timedelta(days=1)
    return out


def sharpe_from_daily(daily_pnls: Sequence[float], starting_cash: float) -> float:
    """Annualized Sharpe of daily returns (pnl / starting_cash), rf=0."""
    n = len(daily_pnls)
    if n < 2 or starting_cash <= 0:
        return 0.0
    rets = [p / starting_cash for p in daily_pnls]
    mu = sum(rets) / n
    var = sum((r - mu) ** 2 for r in rets) / (n - 1)
    if var <= 0:
        return 0.0
    return mu / math.sqrt(var) * math.sqrt(TRADING_DAYS_PER_YEAR)


def sharpe_per_trade(pnls: Sequence[float]) -> float:
    """Per-trade (non-annualized) Sharpe -- the unit DSR operates in."""
    n = len(pnls)
    if n < 2:
        return 0.0
    mu = sum(pnls) / n
    var = sum((p - mu) ** 2 for p in pnls) / (n - 1)
    if var <= 0:
        return 0.0
    return mu / math.sqrt(var)


def _moments(pnls: Sequence[float]) -> Tuple[float, float]:
    """(skewness, kurtosis) -- plain sample moments; kurtosis is NON-excess
    (normal = 3), which is what the DSR formula expects."""
    n = len(pnls)
    if n < 4:
        return 0.0, 3.0
    mu = sum(pnls) / n
    m2 = sum((p - mu) ** 2 for p in pnls) / n
    if m2 <= 0:
        return 0.0, 3.0
    m3 = sum((p - mu) ** 3 for p in pnls) / n
    m4 = sum((p - mu) ** 4 for p in pnls) / n
    return m3 / m2 ** 1.5, m4 / m2 ** 2


def summarize_trades(trades: Sequence[dict], commission_per_contract: float,
                     starting_cash: float,
                     window_start: Optional[date] = None,
                     window_end: Optional[date] = None) -> dict:
    """One dict with everything the funnel filters need."""
    pnls = net_trade_pnls(trades, commission_per_contract)
    path = equity_path(pnls, starting_cash)
    daily = daily_pnl_series(trades, commission_per_contract,
                             window_start, window_end)
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gross_w, gross_l = sum(wins), abs(sum(losses))
    skew, kurt = _moments(pnls)
    return {
        "trades": len(pnls),
        "net_pnl": round(sum(pnls), 2),
        "win_rate_pct": round(len(wins) / len(pnls) * 100.0, 2) if pnls else 0.0,
        "profit_factor": round(gross_w / gross_l, 3) if gross_l > 0 else (999.0 if gross_w > 0 else 0.0),
        "avg_trade_pnl": round(sum(pnls) / len(pnls), 2) if pnls else 0.0,
        "sharpe_daily": round(sharpe_from_daily(daily, starting_cash), 3),
        "sharpe_per_trade": round(sharpe_per_trade(pnls), 4),
        "max_drawdown_pct": round(max_drawdown_pct(path, starting_cash), 2),
        "skew": round(skew, 3),
        "kurtosis": round(kurt, 3),
        "daily_obs": len(daily),
    }


# ---------------------------------------------------------------------------
# Multiple-testing correction (Bailey & Lopez de Prado, 2014)
# ---------------------------------------------------------------------------
def inv_norm_cdf(p: float) -> float:
    """Acklam's rational approximation of the standard normal quantile."""
    if not 0.0 < p < 1.0:
        raise ValueError("p must be in (0,1)")
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
         1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
         3.754408661907416e+00]
    plow, phigh = 0.02425, 1 - 0.02425
    if p < plow:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
               ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    if p > phigh:
        q = math.sqrt(-2 * math.log(1 - p))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
               ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / \
           (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)


def norm_cdf(x: float) -> float:
    return (1.0 + math.erf(x / math.sqrt(2.0))) / 2.0


def expected_max_sharpe(n_trials: int, sr_variance: float) -> float:
    """E[max per-trade SR] across n_trials pure-noise strategies whose SR
    estimates have variance sr_variance (Bailey/LdP false-strategy theorem).
    This is the bar an observed SR must clear to mean anything."""
    if n_trials <= 1 or sr_variance <= 0:
        return 0.0
    e = math.e
    return math.sqrt(sr_variance) * (
        (1 - EULER_GAMMA) * inv_norm_cdf(1 - 1.0 / n_trials)
        + EULER_GAMMA * inv_norm_cdf(1 - 1.0 / (n_trials * e))
    )


def deflated_sharpe_prob(sr_observed: float, sr_benchmark: float, n_obs: int,
                         skew: float, kurtosis: float) -> float:
    """P(true SR > benchmark) given an observed per-trade SR over n_obs
    trades with the given return skew/kurtosis (non-excess). Bailey & LdP
    'Deflated Sharpe Ratio' (2014). Conservative on degenerate inputs."""
    if n_obs < 2:
        return 0.0
    denom_sq = 1.0 - skew * sr_observed + (kurtosis - 1.0) / 4.0 * sr_observed ** 2
    if denom_sq <= 0:
        return 0.0
    z = (sr_observed - sr_benchmark) * math.sqrt(n_obs - 1) / math.sqrt(denom_sq)
    return norm_cdf(z)


# ---------------------------------------------------------------------------
# Self-test (offline, no files)
# ---------------------------------------------------------------------------
def self_test() -> int:
    failures: List[str] = []

    def T(i, entry, exit_, day):
        return {"entry_premium": entry, "exit_premium": exit_, "quantity": 1,
                "entry_time": f"2026-06-{day:02d}T14:{i:02d}:00+00:00",
                "exit_time": f"2026-06-{day:02d}T15:{i:02d}:00+00:00"}

    # net pnl: +0.10 premium = $10 gross, $2 commissions -> $8
    pnls = net_trade_pnls([T(0, 0.50, 0.60, 1)], 1.0)
    if len(pnls) != 1 or not math.isclose(pnls[0], 8.0, rel_tol=1e-9):
        failures.append(f"net pnl wrong: {pnls}")
    # open trade skipped
    if net_trade_pnls([{"entry_premium": 0.5, "exit_premium": None}], 1.0):
        failures.append("open trade not skipped")

    # drawdown: 10000 -> 10100 -> 9700 -> 9900: peak 10100, trough 9700 = 3.9604%
    path = [10100.0, 9700.0, 9900.0]
    dd = max_drawdown_pct(path, 10000.0)
    if not math.isclose(dd, (10100 - 9700) / 10100 * 100, rel_tol=1e-9):
        failures.append(f"max DD wrong: {dd}")
    # never-above-start path: DD measured from starting cash
    dd2 = max_drawdown_pct([9500.0], 10000.0)
    if not math.isclose(dd2, 5.0, rel_tol=1e-9):
        failures.append(f"DD from starting peak wrong: {dd2}")

    # daily series: two business days + weekend gap zero-filled
    trades = [T(0, 0.50, 0.60, 5), T(1, 0.50, 0.60, 8)]  # Fri Jun 5, Mon Jun 8
    daily = daily_pnl_series(trades, 1.0, date(2026, 6, 5), date(2026, 6, 8))
    if len(daily) != 2 or not all(math.isclose(d, 8.0, rel_tol=1e-9) for d in daily):
        failures.append(f"daily zero-fill wrong: {daily}")

    # sharpe: constant positive daily pnl has zero variance -> 0.0 by guard;
    # alternating +/- has ~0 mean -> near 0; steady-vs-noisy ordering holds
    steady = [10.0, 12.0, 11.0, 13.0, 12.0] * 10
    noisy = [60.0, -45.0, 55.0, -40.0, 28.0] * 10
    if not (sharpe_from_daily(steady, 10000) > sharpe_from_daily(noisy, 10000) > 0):
        failures.append("sharpe ordering violated")

    # inverse normal CDF spot checks
    for p, want in [(0.975, 1.959964), (0.5, 0.0), (0.05, -1.644854)]:
        got = inv_norm_cdf(p)
        if abs(got - want) > 1e-4:
            failures.append(f"inv_norm_cdf({p}) = {got}, want {want}")

    # expected max sharpe grows with trial count
    e10, e1000 = expected_max_sharpe(10, 0.01), expected_max_sharpe(1000, 0.01)
    if not (0 < e10 < e1000):
        failures.append(f"expected_max_sharpe not increasing: {e10} vs {e1000}")

    # DSR: strong SR over many obs ~1.0; same SR vs higher benchmark is lower
    hi = deflated_sharpe_prob(0.3, 0.05, 200, 0.0, 3.0)
    lo = deflated_sharpe_prob(0.3, 0.25, 200, 0.0, 3.0)
    if not (hi > 0.99 and lo < hi):
        failures.append(f"DSR sanity failed: hi={hi} lo={lo}")
    # negative skew + fat tails must reduce confidence vs clean normal
    fat = deflated_sharpe_prob(0.3, 0.05, 200, -1.5, 8.0)
    if not (fat < hi):
        failures.append(f"DSR ignores skew/kurtosis: {fat} !< {hi}")

    # summarize end-to-end shape
    m = summarize_trades(trades, 1.0, 10000.0, date(2026, 6, 5), date(2026, 6, 8))
    if m["trades"] != 2 or m["net_pnl"] != 16.0 or m["max_drawdown_pct"] != 0.0:
        failures.append(f"summarize wrong: {m}")

    if failures:
        for f in failures:
            print(f"[SELF-TEST] FAIL: {f}")
        return 1
    print("[SELF-TEST] PASS: net pnl, drawdown (incl. starting-peak), daily "
          "zero-fill, sharpe ordering, inv-norm CDF, expected-max-SR growth, "
          "DSR sanity + skew/kurt penalty, summarize shape")
    return 0


if __name__ == "__main__":
    sys.exit(self_test() if "--self-test" in sys.argv else self_test())
