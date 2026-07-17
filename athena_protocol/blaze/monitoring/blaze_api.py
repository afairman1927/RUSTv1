"""
BLAZE Monitoring API + Inline Dashboard
=======================================

Standalone FastAPI on port 8001 (Athena uses 8000). Endpoints:

    GET  /                  -> HTML dashboard (self-contained, no build step)
    GET  /api/blaze/status  -> latest snapshot from blaze_status.json
    GET  /api/blaze/config  -> config summary (no secrets)
    GET  /api/blaze/trades  -> journal summary
    GET  /api/blaze/rate    -> live rate-limiter snapshot (from a fresh limiter
                                created just for reads — the brain has its own)
    GET  /health

Launch:
    uvicorn athena_protocol.blaze.monitoring.blaze_api:app --port 8001

The HTML dashboard polls /api/blaze/status every 2 seconds and shows:
  - Brain heartbeat + uptime + loop count
  - Alpaca reachable? feed?
  - Public.com reachable?
  - Rate limiter capacity gauge (tokens available)
  - GME override status + last override timestamp
  - Trade counts
  - Per-symbol snapshot table
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse

from ..config import load_config
from ..execution.rate_limiter import RateLimiter
from ..execution.trade_journal import TradeJournal
from .status_emitter import StatusEmitter

app = FastAPI(title="BLAZE Monitoring", version="0.1.0-scaffold")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _config():
    return load_config()


@app.get("/health")
async def health():
    return {"status": "healthy", "service": "blaze-monitor"}


@app.get("/api/blaze/config")
async def get_config():
    return _config().summary()


@app.get("/api/blaze/status")
async def get_status():
    cfg = _config()
    emitter = StatusEmitter(cfg.status_snapshot_path)
    snapshot = emitter.read()
    if not snapshot:
        raise HTTPException(
            status_code=503,
            detail=(
                "No status snapshot found. Start the health daemon: "
                "python -m athena_protocol.blaze.monitoring.blaze_health"
            ),
        )
    return snapshot


@app.get("/api/blaze/trades")
async def get_trades():
    cfg = _config()
    journal = TradeJournal(cfg.trade_journal_path)
    return {
        "summary": journal.summary(),
        "recent": journal.load_all()[-20:],  # last 20 records
    }


@app.get("/api/blaze/rate")
async def get_rate_status():
    """Read-only limiter view (does NOT reflect the brain's actual bucket)."""
    cfg = _config()
    # Snapshot the persisted status if available
    emitter = StatusEmitter(cfg.status_snapshot_path)
    snap = emitter.read()
    if snap and "rate_limiter" in snap:
        return snap["rate_limiter"]
    # Fallback: fresh limiter (brand new, at capacity)
    return RateLimiter(
        rate_hz=cfg.public_com.rate_limit_hz,
        capacity=cfg.public_com.rate_limit_capacity,
        name="public_com",
        audit_log_path=cfg.rate_override_audit_path,
    ).status().__dict__


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>BLAZE Monitor</title>
<style>
  * { box-sizing: border-box; }
  body {
    margin: 0; padding: 24px;
    background: #0a0e1a; color: #e6ebf5;
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, sans-serif;
  }
  h1 { margin: 0 0 4px; font-size: 28px; color: #ff8c42; letter-spacing: 0.02em; }
  h1 span.acronym { color: #7a8397; font-size: 14px; font-weight: 400; margin-left: 12px; }
  .subtitle { color: #7a8397; font-size: 14px; margin-bottom: 24px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; }
  .card {
    background: #131a2e; border: 1px solid #253055; border-radius: 8px; padding: 16px;
  }
  .card h2 { margin: 0 0 12px; font-size: 13px; text-transform: uppercase;
              letter-spacing: 0.08em; color: #7a8397; }
  .metric { font-size: 24px; font-weight: 600; }
  .metric.good { color: #4ade80; }
  .metric.bad  { color: #f87171; }
  .metric.warn { color: #facc15; }
  .row { display: flex; justify-content: space-between; align-items: center;
          font-size: 13px; padding: 4px 0; border-top: 1px solid #253055; }
  .row:first-of-type { border-top: none; }
  .row .k { color: #7a8397; }
  .row .v { color: #e6ebf5; font-family: 'SF Mono', 'Consolas', monospace; }
  .gauge { width: 100%; height: 8px; background: #253055; border-radius: 4px; overflow: hidden; margin-top: 8px; }
  .gauge .fill { height: 100%; background: linear-gradient(90deg, #4ade80, #facc15, #f87171);
                  transition: width 0.3s; }
  table { width: 100%; border-collapse: collapse; font-size: 12px; margin-top: 8px; }
  th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid #253055; }
  th { color: #7a8397; font-weight: 500; text-transform: uppercase; letter-spacing: 0.05em; font-size: 11px; }
  td.num { text-align: right; font-family: 'SF Mono', 'Consolas', monospace; }
  .footer { margin-top: 32px; text-align: center; color: #4a5578; font-size: 12px; }
  .override { background: #7f1d1d; border-color: #dc2626; color: #fecaca; }
</style>
</head>
<body>
  <h1>BLAZE Monitor <span class="acronym">Brain Logic Automated Zenith Execution</span></h1>
  <div class="subtitle" id="subtitle">Loading…</div>

  <div class="grid" id="cards"></div>

  <div class="card" style="margin-top:16px" id="symbols-card">
    <h2>Universe Snapshot</h2>
    <table id="symbols"></table>
  </div>

  <div class="footer">
    BLAZE 0.1.0-scaffold — Public.com brokerage — 10 req/sec HARD ceiling — GME override via
    <code>BLAZE_RATE_OVERRIDE=1</code>
  </div>

<script>
async function fetchStatus() {
  try {
    const r = await fetch('/api/blaze/status');
    if (!r.ok) throw new Error(await r.text());
    return await r.json();
  } catch (e) {
    return { error: e.message };
  }
}

function pill(ok, text) {
  const cls = ok ? 'good' : 'bad';
  return `<span class="metric ${cls}">${text}</span>`;
}

function fmtSecs(n) { return n == null ? '—' : `${n}s`; }
function fmtNum(n)  { return n == null ? '—' : n.toLocaleString(); }

function render(s) {
  if (s.error) {
    document.getElementById('subtitle').textContent = `⚠️ ${s.error}`;
    return;
  }
  document.getElementById('subtitle').textContent =
    `Generated at ${s.generated_at_et || '?'} — auto-refreshes every 2s`;

  const b  = s.brain      || {};
  const a  = s.alpaca     || {};
  const p  = s.public_com || {};
  const rl = s.rate_limiter || {};
  const t  = s.trades     || {};

  const overrideBanner = rl.override_active
    ? `<div class="card override"><h2>⚠️ Rate Override ACTIVE</h2>
       <div class="metric">GME emergency bypass engaged</div>
       <div class="row"><span class="k">Last override</span><span class="v">${rl.last_override_ts || 'n/a'}</span></div>
       <div class="row"><span class="k">Total overrides</span><span class="v">${rl.total_overrides}</span></div>
       </div>` : '';

  const capPct = rl.utilization_pct == null ? 0 : rl.utilization_pct;

  document.getElementById('cards').innerHTML = `
    ${overrideBanner}
    <div class="card">
      <h2>Brain</h2>
      ${pill(b.running, b.running ? 'RUNNING' : 'DOWN')}
      <div class="row"><span class="k">Loops</span><span class="v">${fmtNum(b.loop_count)}</span></div>
      <div class="row"><span class="k">Uptime</span><span class="v">${fmtSecs(b.uptime_seconds)}</span></div>
      <div class="row"><span class="k">Since heartbeat</span><span class="v">${fmtSecs(b.seconds_since_heartbeat)}</span></div>
      <div class="row"><span class="k">Strategy</span><span class="v">${(b.strategy && b.strategy.name) || '—'}</span></div>
    </div>
    <div class="card">
      <h2>Alpaca (data)</h2>
      ${pill(a.reachable, a.reachable ? 'CONNECTED' : (a.configured ? 'UNREACHABLE' : 'NOT CONFIGURED'))}
      <div class="row"><span class="k">Feed</span><span class="v">${a.feed || '—'}</span></div>
      <div class="row"><span class="k">Symbols with bars</span><span class="v">${(a.symbols_with_recent_bars || []).length}</span></div>
    </div>
    <div class="card">
      <h2>Public.com (execution)</h2>
      ${pill(p.reachable, p.reachable ? 'CONNECTED' : (p.configured ? 'UNREACHABLE' : 'NOT CONFIGURED'))}
      <div class="row"><span class="k">Base URL</span><span class="v">${p.base_url || '—'}</span></div>
      <div class="row"><span class="k">Has token</span><span class="v">${(p.token && p.token.has_token) ? 'yes' : 'no'}</span></div>
      <div class="row"><span class="k">Next token refresh</span><span class="v">${(p.token && p.token.seconds_until_refresh != null) ? Math.round(p.token.seconds_until_refresh) + 's' : '—'}</span></div>
      <div class="row"><span class="k">Token refreshes</span><span class="v">${(p.token && p.token.total_refreshes) || 0}</span></div>
      <div class="row"><span class="k">Refresh failures</span><span class="v">${(p.token && p.token.total_refresh_failures) || 0}</span></div>
      ${p.reason ? `<div class="row"><span class="k">Reason</span><span class="v">${p.reason.slice(0, 60)}</span></div>` : ''}
    </div>
    <div class="card">
      <h2>Rate Limiter (10/sec HARD)</h2>
      <div class="metric ${rl.override_active ? 'bad' : 'good'}">${(rl.tokens_available || 0).toFixed(1)} / ${rl.capacity || 10}</div>
      <div class="gauge"><div class="fill" style="width:${capPct}%"></div></div>
      <div class="row"><span class="k">Total calls</span><span class="v">${fmtNum(rl.total_calls)}</span></div>
      <div class="row"><span class="k">Overrides used</span><span class="v">${fmtNum(rl.total_overrides)}</span></div>
      <div class="row"><span class="k">Slept for</span><span class="v">${fmtSecs(rl.total_sleep_seconds)}</span></div>
    </div>
    <div class="card">
      <h2>Trades</h2>
      <div class="metric ${((t.total_pnl || 0) >= 0) ? 'good' : 'bad'}">$${(t.total_pnl || 0).toFixed(2)}</div>
      <div class="row"><span class="k">Filled trades</span><span class="v">${fmtNum(t.filled_trades)}</span></div>
      <div class="row"><span class="k">Signal-only</span><span class="v">${fmtNum(t.signal_only)}</span></div>
      <div class="row"><span class="k">Win rate</span><span class="v">${t.win_rate_pct || 0}%</span></div>
    </div>
  `;

  // Symbols table
  const symbols = (s.snapshot && s.snapshot.symbols) || [];
  const table = document.getElementById('symbols');
  if (symbols.length) {
    table.innerHTML = `
      <tr><th>Symbol</th><th class="num">Last</th><th class="num">Z-score</th>
          <th class="num">Buffer</th><th class="num">Age (s)</th></tr>
      ${symbols.map(sy => `
        <tr>
          <td>${sy.symbol}</td>
          <td class="num">${sy.last_price != null ? sy.last_price : '—'}</td>
          <td class="num">${sy.zscore != null ? sy.zscore : '—'}</td>
          <td class="num">${sy.buffer_len}</td>
          <td class="num">${sy.seconds_since_last_bar != null ? sy.seconds_since_last_bar : '—'}</td>
        </tr>
      `).join('')}
    `;
  } else {
    table.innerHTML = '<tr><td colspan="5">No snapshot yet.</td></tr>';
  }
}

async function tick() {
  const s = await fetchStatus();
  render(s);
}

tick();
setInterval(tick, 2000);
</script>
</body>
</html>"""


@app.get("/", response_class=HTMLResponse)
async def dashboard():
    return HTMLResponse(DASHBOARD_HTML)
