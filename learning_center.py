"""
Athena Learning Center
======================
Run from:  C:\\Users\\afair\\THE PUB\\RUSTv1\\
Output:    learning_center.html  (auto-opens in browser)

Reads vix_trades.json, does full statistical analysis, and generates
a self-contained HTML dashboard with charts and strategy recommendations.
"""

import json, math, statistics, webbrowser, os, sys
from datetime import datetime, timezone, timedelta
from collections import defaultdict, Counter
from pathlib import Path

# ── Load & repair JSON (brain writes live, file may be truncated) ──────────────
def load_trades(path):
    with open(path, "r", errors="replace") as f:
        raw = f.read().strip()
    last = raw.rfind("}")
    if last == -1:
        return []
    raw = raw[:last + 1]
    if not raw.endswith("]"):
        raw += "]"
    if not raw.startswith("["):
        raw = "[" + raw
    try:
        trades = json.loads(raw)
    except json.JSONDecodeError:
        # Try line-by-line recovery
        trades = []
        for line in raw.splitlines():
            line = line.strip().rstrip(",")
            if line.startswith("{") and line.endswith("}"):
                try:
                    trades.append(json.loads(line))
                except Exception:
                    pass
    trades.sort(key=lambda t: t.get("entry_timestamp", ""))
    return trades


# ── Helpers ────────────────────────────────────────────────────────────────────
def safe_mean(lst):
    return statistics.mean(lst) if lst else 0.0

def safe_stdev(lst):
    return statistics.stdev(lst) if len(lst) >= 2 else 0.0

def win_rate(group, key="premium_pnl"):
    wins = [t for t in group if t.get(key, 0) > 0]
    return len(wins) / len(group) if group else 0.0

def avg_pnl(group, key="premium_pnl"):
    vals = [t.get(key, 0) for t in group]
    return safe_mean(vals)

def sharpe(group, key="premium_pnl"):
    vals = [t.get(key, 0) for t in group]
    if len(vals) < 2:
        return 0.0
    m = safe_mean(vals)
    s = safe_stdev(vals)
    return (m / s) if s > 0 else 0.0


# ── VIX Trend Classification ───────────────────────────────────────────────────
def classify_vix_trend(trades, window=6):
    """
    For each trade, look back `window` trades at their entry_vix and compute a slope.
    Returns list of ('rising'|'falling'|'flat') matching trades list.
    """
    vix_vals = [t.get("entry_vix", 0) for t in trades]
    trends = []
    for i, t in enumerate(trades):
        if i < window:
            trends.append("flat")
            continue
        window_vix = vix_vals[i - window : i]
        avg_early = safe_mean(window_vix[:window // 2])
        avg_late = safe_mean(window_vix[window // 2:])
        delta = avg_late - avg_early
        if delta > 0.20:
            trends.append("rising")
        elif delta < -0.20:
            trends.append("falling")
        else:
            trends.append("flat")
    return trends


# ── Build cumulative P&L series ────────────────────────────────────────────────
def cumulative_pnl(trades, key="premium_pnl"):
    cum = []
    total = 0.0
    for t in trades:
        total += t.get(key, 0)
        cum.append(round(total, 5))
    return cum


# ── JSON-safe encoder ──────────────────────────────────────────────────────────
def jdumps(obj):
    return json.dumps(obj, default=str)


# ── Main analysis ──────────────────────────────────────────────────────────────
def analyse(trades):
    if not trades:
        return {}

    n = len(trades)
    pnls = [t.get("premium_pnl", 0) for t in trades]
    total_pnl = sum(pnls)
    wins_n = sum(1 for p in pnls if p > 0)
    losses_n = n - wins_n
    win_pnls = [p for p in pnls if p > 0]
    loss_pnls = [p for p in pnls if p <= 0]
    spread_costs = [t.get("exit_spread_est", 0) for t in trades if t.get("exit_spread_est", 0) > 0]

    # --- Exit reasons ---
    exit_reasons = Counter(t.get("reason", "unknown") for t in trades)
    flatten_count = sum(v for k, v in exit_reasons.items() if "flatten" in k.lower() or "expir" in k.lower())
    reversion_count = sum(v for k, v in exit_reasons.items() if "reversion" in k.lower())

    # --- PUT vs CALL ---
    puts  = [t for t in trades if t.get("side") == "PUT"]
    calls = [t for t in trades if t.get("side") == "CALL"]

    # --- Z-score buckets ---
    z_buckets = {}
    for lo, hi, label in [(2.0, 2.5, "2.0-2.5σ"), (2.5, 3.0, "2.5-3.0σ"), (3.0, 99, "3.0σ+")]:
        grp = [t for t in trades if lo <= abs(t.get("entry_zscore", 0)) < hi]
        z_buckets[label] = {
            "n": len(grp),
            "win_rate": round(win_rate(grp) * 100, 1),
            "avg_pnl": round(avg_pnl(grp), 5),
            "sharpe": round(sharpe(grp), 3),
        }

    # --- VIX level buckets ---
    vix_buckets = {}
    for lo, hi, label in [(0, 15, "<15"), (15, 18, "15-18"), (18, 20, "18-20"), (20, 25, "20-25"), (25, 99, "25+")]:
        grp = [t for t in trades if lo <= t.get("entry_vix", 0) < hi]
        if grp:
            vix_buckets[label] = {
                "n": len(grp),
                "win_rate": round(win_rate(grp) * 100, 1),
                "avg_pnl": round(avg_pnl(grp), 5),
            }

    # --- VIX trend analysis ---
    vix_trends = classify_vix_trend(trades)
    trend_perf = defaultdict(list)
    for t, trend in zip(trades, vix_trends):
        key = f"{t.get('side','?')}_{trend}"
        trend_perf[key].append(t.get("premium_pnl", 0))

    trend_table = {}
    for k, vals in trend_perf.items():
        wins_t = sum(1 for v in vals if v > 0)
        trend_table[k] = {
            "n": len(vals),
            "win_rate": round(100 * wins_t / len(vals), 1),
            "avg_pnl": round(safe_mean(vals), 5),
        }

    # --- Session breakdown ---
    sessions = defaultdict(list)
    for t in trades:
        s = t.get("session", "legacy")
        sessions[s].append(t.get("premium_pnl", 0))
    session_table = {s: {"n": len(v), "win_rate": round(100 * sum(1 for x in v if x > 0) / len(v), 1),
                         "avg_pnl": round(safe_mean(v), 5)} for s, v in sessions.items()}

    # --- Hold time analysis ---
    hold_buckets = {}
    for lo, hi, label in [(0, 2, "<2min"), (2, 5, "2-5min"), (5, 15, "5-15min"), (15, 999, "15min+")]:
        grp = [t for t in trades if lo <= t.get("held_min", 0) < hi]
        if grp:
            hold_buckets[label] = {
                "n": len(grp),
                "win_rate": round(win_rate(grp) * 100, 1),
                "avg_pnl": round(avg_pnl(grp), 5),
            }

    # --- Recommendations ---
    recs = []
    if flatten_count / n > 0.40:
        recs.append({
            "severity": "critical",
            "title": f"{flatten_count}/{n} trades exited by EOD flatten ({100*flatten_count//n}%)",
            "detail": "Most positions never got to resolve naturally. The 9:13 AM flatten window is killing trades that entered during ETH. "
                      "Consider: (1) tighten exit_band_tol from 1.0 → 0.6 to exit faster before flatten, "
                      "(2) restrict ETH entries to after 7:00 AM so positions have time to work before 9:13, "
                      "(3) or disable ETH trading entirely until you have more RTH data."
        })

    best_z = max(z_buckets.items(), key=lambda x: x[1]["avg_pnl"])[0]
    if z_buckets[best_z]["avg_pnl"] > avg_pnl(trades):
        recs.append({
            "severity": "opportunity",
            "title": f"Z-score {best_z} outperforms — consider raising entry threshold",
            "detail": f"Entries at {best_z} show {z_buckets[best_z]['win_rate']}% win rate and "
                      f"{z_buckets[best_z]['avg_pnl']:+.4f} avg P&L. Lower z-score entries drag the average down. "
                      "Try setting bb_std_multiplier to 2.3 or higher to filter out weak signals."
        })

    if spread_costs:
        avg_spread = safe_mean(spread_costs)
        avg_premium = safe_mean([t.get("entry_premium", 1) for t in trades if t.get("exit_spread_est")])
        recs.append({
            "severity": "info",
            "title": f"Avg spread cost: ${avg_spread:.3f} ({100*avg_spread/avg_premium:.1f}% of premium)",
            "detail": "VIX options are ATM — spread is approximately 10% of premium. "
                      "This is the minimum friction cost per trade. To overcome it you need "
                      "mean reversion of at least 0.1σ to break even. Focus on high z-score entries only."
        })

    # Current VIX trend signal
    recent_vix = [t.get("entry_vix", 0) for t in trades[-10:]]
    if len(recent_vix) >= 6:
        early = safe_mean(recent_vix[:3])
        late  = safe_mean(recent_vix[-3:])
        drift = late - early
        if drift < -0.3:
            trend_signal = "FALLING"
            trend_rec = "VIX is in a DOWNTREND. PUT entries (fading spikes in a falling market) have higher edge. CALLs are counter-trend — size down or skip."
        elif drift > 0.3:
            trend_signal = "RISING"
            trend_rec = "VIX is in an UPTREND. CALL entries (fading dips in a rising market) have higher edge. PUTs are counter-trend — size down or skip."
        else:
            trend_signal = "FLAT"
            trend_rec = "VIX is moving sideways. Both PUT and CALL entries have similar edge. Focus on z-score strength and VVIX for confirmation."
    else:
        trend_signal = "UNKNOWN"
        trend_rec = "Insufficient data for trend detection."

    recs.append({
        "severity": "signal",
        "title": f"Current VIX macro trend: {trend_signal}",
        "detail": trend_rec
    })

    return {
        "n": n,
        "total_pnl": round(total_pnl, 5),
        "win_rate": round(100 * wins_n / n, 1),
        "wins": wins_n,
        "losses": losses_n,
        "avg_pnl": round(avg_pnl(trades), 5),
        "avg_win": round(safe_mean(win_pnls), 5) if win_pnls else 0,
        "avg_loss": round(safe_mean(loss_pnls), 5) if loss_pnls else 0,
        "sharpe": round(sharpe(trades), 3),
        "flatten_count": flatten_count,
        "reversion_count": reversion_count,
        "exit_reasons": dict(exit_reasons),
        "puts_n": len(puts),
        "calls_n": len(calls),
        "puts_wr": round(win_rate(puts) * 100, 1),
        "calls_wr": round(win_rate(calls) * 100, 1),
        "puts_avg": round(avg_pnl(puts), 5),
        "calls_avg": round(avg_pnl(calls), 5),
        "z_buckets": z_buckets,
        "vix_buckets": vix_buckets,
        "trend_table": trend_table,
        "session_table": session_table,
        "hold_buckets": hold_buckets,
        "cum_pnl": cumulative_pnl(trades),
        "pnl_series": [round(p, 5) for p in pnls],
        "vix_series": [t.get("entry_vix", 0) for t in trades],
        "z_series": [round(abs(t.get("entry_zscore", 0)), 3) for t in trades],
        "held_series": [round(t.get("held_min", 0), 2) for t in trades],
        "side_series": [t.get("side", "?") for t in trades],
        "ts_series": [t.get("entry_timestamp", "")[:16].replace("T", " ") for t in trades],
        "reason_series": [t.get("reason", "?") for t in trades],
        "trend_signal": trend_signal,
        "trend_rec": trend_rec,
        "recommendations": recs,
        "avg_spread": round(safe_mean(spread_costs), 4) if spread_costs else 0,
        "spread_trades_n": len(spread_costs),
        "date_range": f"{trades[0]['entry_timestamp'][:10]} → {trades[-1]['entry_timestamp'][:10]}",
    }


# ── HTML template ──────────────────────────────────────────────────────────────
HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Athena Learning Center</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<style>
  :root {{
    --bg: #070c14; --surface: #0d1520; --border: #1a2840;
    --accent: #00d4ff; --accent2: #7c3aed; --green: #10b981;
    --red: #f43f5e; --yellow: #f59e0b; --text: #e2e8f0; --muted: #64748b;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ background: var(--bg); color: var(--text); font-family: 'Segoe UI', system-ui, sans-serif; padding: 24px; }}
  h1 {{ font-size: 1.6rem; color: var(--accent); letter-spacing: 0.08em; text-transform: uppercase; margin-bottom: 4px; }}
  .subtitle {{ color: var(--muted); font-size: 0.85rem; margin-bottom: 28px; }}
  .grid-4 {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 14px; margin-bottom: 24px; }}
  .grid-2 {{ display: grid; grid-template-columns: repeat(2, 1fr); gap: 14px; margin-bottom: 24px; }}
  .grid-3 {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; margin-bottom: 24px; }}
  .card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 18px; }}
  .card h2 {{ font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.1em; color: var(--muted); margin-bottom: 8px; }}
  .big-num {{ font-size: 2rem; font-weight: 700; line-height: 1; }}
  .green {{ color: var(--green); }} .red {{ color: var(--red); }} .yellow {{ color: var(--yellow); }} .accent {{ color: var(--accent); }}
  .chart-card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 18px; margin-bottom: 24px; }}
  .chart-card h3 {{ font-size: 0.9rem; font-weight: 600; margin-bottom: 14px; color: var(--accent); }}
  canvas {{ max-height: 240px; }}
  .rec-list {{ display: flex; flex-direction: column; gap: 12px; margin-bottom: 24px; }}
  .rec {{ border-radius: 8px; padding: 14px 18px; border-left: 4px solid; }}
  .rec.critical {{ background: #2d0d14; border-color: var(--red); }}
  .rec.opportunity {{ background: #0d2d1a; border-color: var(--green); }}
  .rec.info {{ background: #1a1a0d; border-color: var(--yellow); }}
  .rec.signal {{ background: #0d1a2d; border-color: var(--accent); }}
  .rec h4 {{ font-size: 0.9rem; font-weight: 600; margin-bottom: 4px; }}
  .rec p {{ font-size: 0.82rem; color: #94a3b8; line-height: 1.5; }}
  .table-wrap {{ overflow-x: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.83rem; }}
  th {{ text-align: left; padding: 8px 12px; border-bottom: 1px solid var(--border); color: var(--muted); font-weight: 500; text-transform: uppercase; font-size: 0.72rem; letter-spacing: 0.08em; }}
  td {{ padding: 8px 12px; border-bottom: 1px solid #111d2e; }}
  tr:hover td {{ background: #0d1a2d; }}
  .trend-badge {{ display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: 0.75rem; font-weight: 600; }}
  .badge-rising {{ background: #2d0d14; color: var(--red); }}
  .badge-falling {{ background: #0d2d1a; color: var(--green); }}
  .badge-flat {{ background: #1a1a2d; color: var(--muted); }}
  .badge-unknown {{ background: #1a1a2d; color: var(--muted); }}
  .section-header {{ font-size: 1rem; font-weight: 600; color: var(--accent); margin: 28px 0 14px; text-transform: uppercase; letter-spacing: 0.08em; border-bottom: 1px solid var(--border); padding-bottom: 8px; }}
  .generated {{ color: var(--muted); font-size: 0.75rem; margin-top: 32px; text-align: center; }}
</style>
</head>
<body>
<h1>⚡ Athena Learning Center</h1>
<p class="subtitle">Trade intelligence from {date_range} &nbsp;·&nbsp; {n} trades analysed &nbsp;·&nbsp; Generated {now}</p>

<div class="section-header">Performance Overview</div>
<div class="grid-4">
  <div class="card">
    <h2>Total P&amp;L (premium)</h2>
    <div class="big-num {pnl_class}">{total_pnl_fmt}</div>
    <div style="font-size:0.75rem;color:var(--muted);margin-top:6px">per-contract units</div>
  </div>
  <div class="card">
    <h2>Win Rate</h2>
    <div class="big-num {wr_class}">{win_rate}%</div>
    <div style="font-size:0.75rem;color:var(--muted);margin-top:6px">{wins}W / {losses}L of {n}</div>
  </div>
  <div class="card">
    <h2>Avg Win / Avg Loss</h2>
    <div style="font-size:1.3rem;font-weight:700">
      <span class="green">{avg_win_fmt}</span> / <span class="red">{avg_loss_fmt}</span>
    </div>
    <div style="font-size:0.75rem;color:var(--muted);margin-top:6px">reward:risk = {rr:.2f}</div>
  </div>
  <div class="card">
    <h2>Natural Reversion Exits</h2>
    <div class="big-num accent">{reversion_count}</div>
    <div style="font-size:0.75rem;color:var(--muted);margin-top:6px">{flatten_count} forced flatten exits ({flatten_pct:.0f}%)</div>
  </div>
</div>

<div class="section-header">Strategy Recommendations</div>
<div class="rec-list" id="recs"></div>

<div class="section-header">Cumulative P&amp;L</div>
<div class="chart-card">
  <h3>Equity Curve — running premium P&amp;L per trade</h3>
  <canvas id="cumChart"></canvas>
</div>

<div class="section-header">Entry Signal Quality</div>
<div class="grid-2">
  <div class="chart-card" style="margin-bottom:0">
    <h3>Win Rate &amp; Avg P&amp;L by Z-Score Bucket</h3>
    <canvas id="zChart"></canvas>
  </div>
  <div class="chart-card" style="margin-bottom:0">
    <h3>Exit Reason Breakdown</h3>
    <canvas id="exitChart"></canvas>
  </div>
</div>

<div class="section-header" style="margin-top:24px">VIX Trend Intelligence</div>
<div class="grid-2">
  <div class="chart-card" style="margin-bottom:0">
    <h3>VIX Entry Level vs Trade P&amp;L</h3>
    <canvas id="vixPnlChart"></canvas>
  </div>
  <div class="chart-card" style="margin-bottom:0">
    <h3>PUT vs CALL Performance by VIX Trend</h3>
    <canvas id="trendChart"></canvas>
  </div>
</div>

<div class="section-header" style="margin-top:24px">Detailed Breakdown Tables</div>
<div class="grid-2">
  <div class="card">
    <h2>Z-Score Entry Analysis</h2>
    <div class="table-wrap">
      <table id="zTable"></table>
    </div>
  </div>
  <div class="card">
    <h2>VIX Level Buckets</h2>
    <div class="table-wrap">
      <table id="vixTable"></table>
    </div>
  </div>
</div>
<div class="grid-2" style="margin-top:14px">
  <div class="card">
    <h2>PUT vs CALL Side Analysis</h2>
    <div class="table-wrap">
      <table id="sideTable"></table>
    </div>
  </div>
  <div class="card">
    <h2>Hold Time vs Performance</h2>
    <div class="table-wrap">
      <table id="holdTable"></table>
    </div>
  </div>
</div>

<div class="section-header" style="margin-top:24px">VIX Trend × Side Cross-tab</div>
<div class="card">
  <h2>How each side performs when VIX macro trend is rising / falling / flat</h2>
  <div class="table-wrap" style="margin-top:10px">
    <table id="trendTable"></table>
  </div>
</div>

<div class="section-header" style="margin-top:24px">Individual Trade Log</div>
<div class="card">
  <div class="table-wrap">
    <table id="tradeLog"></table>
  </div>
</div>

<p class="generated">Athena Learning Center · {now}</p>

<script>
const DATA = {data_json};

// ── Recs ────────────────────────────────────────────────────────────────────
const recEl = document.getElementById('recs');
DATA.recommendations.forEach(r => {{
  const d = document.createElement('div');
  d.className = 'rec ' + r.severity;
  d.innerHTML = `<h4>${{r.title}}</h4><p>${{r.detail}}</p>`;
  recEl.appendChild(d);
}});

// ── Chart helpers ────────────────────────────────────────────────────────────
Chart.defaults.color = '#64748b';
Chart.defaults.borderColor = '#1a2840';
const C = (id, cfg) => new Chart(document.getElementById(id), cfg);

// ── Cumulative P&L chart ─────────────────────────────────────────────────────
C('cumChart', {{
  type: 'line',
  data: {{
    labels: DATA.ts_series,
    datasets: [{{
      label: 'Cumulative P&L',
      data: DATA.cum_pnl,
      borderColor: '#00d4ff',
      backgroundColor: 'rgba(0,212,255,0.06)',
      fill: true,
      tension: 0.3,
      pointRadius: 2,
      pointHoverRadius: 5,
    }}, {{
      label: 'Zero line',
      data: DATA.cum_pnl.map(() => 0),
      borderColor: '#1a2840',
      borderDash: [4, 4],
      pointRadius: 0,
    }}]
  }},
  options: {{
    responsive: true,
    plugins: {{ legend: {{ display: false }}, tooltip: {{
      callbacks: {{ label: ctx => ` ${{ctx.dataset.label}}: ${{ctx.parsed.y.toFixed(4)}}` }}
    }}}},
    scales: {{
      x: {{ ticks: {{ maxTicksLimit: 12, maxRotation: 45 }} }},
      y: {{ ticks: {{ callback: v => v.toFixed(3) }} }}
    }}
  }}
}});

// ── Z-score chart ────────────────────────────────────────────────────────────
const zLabels = Object.keys(DATA.z_buckets);
C('zChart', {{
  type: 'bar',
  data: {{
    labels: zLabels,
    datasets: [
      {{ label: 'Win Rate %', data: zLabels.map(k => DATA.z_buckets[k].win_rate), backgroundColor: 'rgba(16,185,129,0.6)', yAxisID: 'y' }},
      {{ label: 'Avg P&L', data: zLabels.map(k => DATA.z_buckets[k].avg_pnl * 1000), backgroundColor: 'rgba(0,212,255,0.6)', yAxisID: 'y2' }},
    ]
  }},
  options: {{
    responsive: true,
    plugins: {{ legend: {{ labels: {{ color: '#94a3b8' }} }} }},
    scales: {{
      y:  {{ position: 'left',  title: {{ display: true, text: 'Win %' }} }},
      y2: {{ position: 'right', title: {{ display: true, text: 'Avg P&L (×1000)' }}, grid: {{ drawOnChartArea: false }} }}
    }}
  }}
}});

// ── Exit reason donut ────────────────────────────────────────────────────────
const exitKeys = Object.keys(DATA.exit_reasons);
C('exitChart', {{
  type: 'doughnut',
  data: {{
    labels: exitKeys,
    datasets: [{{ data: exitKeys.map(k => DATA.exit_reasons[k]),
      backgroundColor: ['#f43f5e','#f59e0b','#10b981','#00d4ff','#7c3aed','#64748b'],
    }}]
  }},
  options: {{ responsive: true, plugins: {{ legend: {{ position: 'right', labels: {{ color: '#94a3b8', font: {{ size: 10 }} }} }} }} }}
}});

// ── VIX vs PnL scatter ───────────────────────────────────────────────────────
C('vixPnlChart', {{
  type: 'scatter',
  data: {{
    datasets: [
      {{ label: 'PUTs', data: DATA.vix_series.map((v,i) => DATA.side_series[i]==='PUT' ? {{x:v, y:DATA.pnl_series[i]}} : null).filter(Boolean),
         backgroundColor: 'rgba(244,63,94,0.55)', pointRadius: 4 }},
      {{ label: 'CALLs', data: DATA.vix_series.map((v,i) => DATA.side_series[i]==='CALL' ? {{x:v, y:DATA.pnl_series[i]}} : null).filter(Boolean),
         backgroundColor: 'rgba(0,212,255,0.55)', pointRadius: 4 }},
    ]
  }},
  options: {{
    responsive: true,
    plugins: {{ legend: {{ labels: {{ color: '#94a3b8' }} }} }},
    scales: {{
      x: {{ title: {{ display: true, text: 'VIX at Entry' }} }},
      y: {{ title: {{ display: true, text: 'Premium P&L' }} }}
    }}
  }}
}});

// ── Trend x Side bar ─────────────────────────────────────────────────────────
const trendKeys = ['PUT_rising','PUT_falling','PUT_flat','CALL_rising','CALL_falling','CALL_flat']
  .filter(k => DATA.trend_table[k]);
C('trendChart', {{
  type: 'bar',
  data: {{
    labels: trendKeys,
    datasets: [
      {{ label: 'Win Rate %', data: trendKeys.map(k => (DATA.trend_table[k]||{{}}).win_rate || 0), backgroundColor: 'rgba(16,185,129,0.6)' }},
      {{ label: 'Avg P&L ×1000', data: trendKeys.map(k => ((DATA.trend_table[k]||{{}}).avg_pnl || 0) * 1000), backgroundColor: 'rgba(124,58,237,0.6)' }},
    ]
  }},
  options: {{
    responsive: true,
    plugins: {{ legend: {{ labels: {{ color: '#94a3b8' }} }} }},
    scales: {{ x: {{ ticks: {{ maxRotation: 30 }} }} }}
  }}
}});

// ── Table helper ─────────────────────────────────────────────────────────────
function makeTable(id, headers, rows) {{
  const t = document.getElementById(id);
  const thead = t.createTHead();
  const hr = thead.insertRow();
  headers.forEach(h => {{ const th = document.createElement('th'); th.textContent = h; hr.appendChild(th); }});
  const tbody = t.createTBody();
  rows.forEach(r => {{
    const row = tbody.insertRow();
    r.forEach(cell => {{
      const td = row.insertCell();
      if (typeof cell === 'object' && cell.html) td.innerHTML = cell.html;
      else td.textContent = cell;
    }});
  }});
}}

// Z table
makeTable('zTable', ['Z-Score', 'Trades', 'Win Rate', 'Avg P&L', 'Sharpe'],
  Object.entries(DATA.z_buckets).map(([k,v]) => [k, v.n, v.win_rate+'%', (v.avg_pnl*100).toFixed(3), v.sharpe])
);

// VIX bucket table
makeTable('vixTable', ['VIX Level', 'Trades', 'Win Rate', 'Avg P&L'],
  Object.entries(DATA.vix_buckets).map(([k,v]) => [k, v.n, v.win_rate+'%', (v.avg_pnl*100).toFixed(3)])
);

// Side table
makeTable('sideTable', ['Side', 'Trades', 'Win Rate', 'Avg P&L'],
  [['PUT', DATA.puts_n, DATA.puts_wr+'%', (DATA.puts_avg*100).toFixed(3)],
   ['CALL', DATA.calls_n, DATA.calls_wr+'%', (DATA.calls_avg*100).toFixed(3)]]
);

// Hold time table
makeTable('holdTable', ['Hold Time', 'Trades', 'Win Rate', 'Avg P&L'],
  Object.entries(DATA.hold_buckets).map(([k,v]) => [k, v.n, v.win_rate+'%', (v.avg_pnl*100).toFixed(3)])
);

// Trend cross-tab
const trendRows = Object.entries(DATA.trend_table).map(([k,v]) => {{
  const [side, trend] = k.split('_');
  const badge = `<span class="trend-badge badge-${{trend}}">${{trend}}</span>`;
  return [{{html: side}}, {{html: badge}}, v.n, v.win_rate+'%', (v.avg_pnl*100).toFixed(3)];
}});
makeTable('trendTable', ['Side', 'VIX Trend', 'Trades', 'Win Rate', 'Avg P&L'], trendRows);

// Trade log
const logRows = DATA.ts_series.map((ts,i) => [
  ts,
  DATA.side_series[i],
  DATA.vix_series[i].toFixed(2),
  DATA.z_series[i].toFixed(2),
  DATA.held_series[i].toFixed(1)+'m',
  (DATA.pnl_series[i]*100).toFixed(3),
  DATA.reason_series[i].substring(0,30)
]);
makeTable('tradeLog',
  ['Timestamp','Side','Entry VIX','|Z|','Held','P&L (×100)','Exit Reason'],
  logRows
);
</script>
</body>
</html>"""


# ── Generate ───────────────────────────────────────────────────────────────────
def main():
    root = Path(__file__).parent
    trades_path = root / "vix_trades.json"

    if not trades_path.exists():
        print(f"ERROR: {trades_path} not found.")
        sys.exit(1)

    print(f"Loading trades from {trades_path} ...")
    trades = load_trades(str(trades_path))
    if not trades:
        print("No trades found.")
        sys.exit(1)

    print(f"Analysing {len(trades)} trades ...")
    stats = analyse(trades)

    # Format template variables
    pnl_class = "green" if stats["total_pnl"] >= 0 else "red"
    wr_class = "green" if stats["win_rate"] >= 40 else ("yellow" if stats["win_rate"] >= 25 else "red")
    avg_win = stats["avg_win"]
    avg_loss = stats["avg_loss"]
    rr = abs(avg_win / avg_loss) if avg_loss != 0 else 0

    html = HTML_TEMPLATE.format(
        date_range=stats["date_range"],
        n=stats["n"],
        now=datetime.now().strftime("%Y-%m-%d %H:%M"),
        pnl_class=pnl_class,
        total_pnl_fmt=f"{stats['total_pnl']:+.4f}",
        wr_class=wr_class,
        win_rate=stats["win_rate"],
        wins=stats["wins"],
        losses=stats["losses"],
        avg_win_fmt=f"+{avg_win:.4f}" if avg_win else "0",
        avg_loss_fmt=f"{avg_loss:.4f}",
        rr=rr,
        reversion_count=stats["reversion_count"],
        flatten_count=stats["flatten_count"],
        flatten_pct=100 * stats["flatten_count"] / stats["n"],
        data_json=jdumps(stats),
    )

    out = root / "learning_center.html"
    out.write_text(html, encoding="utf-8")
    print(f"Written → {out}")
    webbrowser.open(out.as_uri())
    print("Opened in browser.")


if __name__ == "__main__":
    main()
