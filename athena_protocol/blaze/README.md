# BLAZE

**Brain Logic Automated Zenith Execution** — a parallel brain to Athena, targeted at Public.com brokerage for products IBKR restricts (leveraged ETFs like TQQQ/SPXL/SOXL and inverse VIX products like SVXY/UVXY/VIXY).

BLAZE lifts Athena's `NO leveraged ETFs/futures` constraint. That constraint applies to the Athena VIX brain running on IBKR only.

## Architecture

```
Alpaca REST/WS  ->  MarketSnapshot  ->  Strategy  ->  PublicComClient
                                                        |
                                                        v
                                              RateLimiter (10/sec HARD)
                                                        |
                                                        v
                                              TradeJournal (blaze_trades.json)

blaze_brain.py  ---writes--->  blaze_heartbeat.json  <---reads---  blaze_health.py
                                                                          |
                                                                          v
                                                                blaze_status.json
                                                                          |
                                                                          v
                                                              blaze_api.py (:8001)
                                                                          |
                                                                          v
                                                          Dashboard @ http://localhost:8001
```

## Public.com authentication (60-minute security window)

Public.com issues **1-hour access tokens**. BLAZE refreshes the token at
the **55-minute mark** (5-minute safety margin) so a stale token never
reaches an outbound call. The token exchange itself consumes one token
from the rate limiter — no bypass for auth.

Flow (matches the standalone sniper at `PUBLIC_BOT_ATHENA\public_client.py`):

```
POST /userapiauthservice/personal/access-tokens
  body:     {"validityInMinutes": 60, "secret": <PUBLIC_API_SECRET_KEY>}
  response: {"accessToken": "..."}
```

The token then goes into `Authorization: Bearer <token>` on every
brokerage call. If Public.com returns a 401 mid-session (clock drift,
early revocation, etc.), BLAZE invalidates its cached token and retries
once with a fresh one.

Token metrics (`total_refreshes`, `total_refresh_failures`,
`seconds_until_refresh`) are exposed on the monitoring dashboard so you
can catch auth trouble immediately.

## The 10 req/sec rule

Public.com's brokerage API caps at 10 requests/second. **BLAZE never breaks this ceiling under normal operation.** The rate limiter blocks (sleeps) when the token bucket is empty.

The ONLY bypass is a manual human override for GME-scale liquidity crises. Two ways to activate:

1. `BLAZE_RATE_OVERRIDE=1` env var (session-wide)
2. `with limiter.emergency("reason"):` context manager (scoped)

Every bypass call gets written to `blaze_rate_override_audit.jsonl` so you can review after the fact. **The brain itself must never auto-enable the override — that's a human decision.**

## Layout

```
athena_protocol/blaze/
├── __init__.py
├── blaze_brain.py                     # entry point (async main loop)
├── config.py                          # env-driven config + universe list
├── requirements.txt
├── .env.example
├── README.md
├── data/
│   ├── alpaca_client.py               # Alpaca REST + WebSocket wrapper
│   ├── public_data_scraper.py         # Public.com data fallback (rate-limited)
│   └── market_snapshot.py             # rolling per-symbol state
├── execution/
│   ├── rate_limiter.py                # 10/sec token bucket + GME override + audit
│   ├── public_client.py               # Public.com REST client (rate-limited)
│   └── trade_journal.py               # ET-ISO trade records (same schema as Athena)
├── monitoring/
│   ├── blaze_health.py                # standalone health daemon (writes status)
│   ├── status_emitter.py              # atomic JSON snapshot writer
│   └── blaze_api.py                   # FastAPI + inline HTML dashboard (port 8001)
└── strategy/
    └── noop_strategy.py               # placeholder — logs signals, never fires
```

## Setup

1. Merge credentials into `.env` at repo root (matches the naming used
   by your standalone Public.com sniper):
   ```
   ALPACA_API_KEY=...
   ALPACA_SECRET_KEY=...
   ALPACA_ENDPOINT=https://paper-api.alpaca.markets
   ALPACA_DATA_FEED=iex

   PUBLIC_API_SECRET_KEY=...
   PUBLIC_ACCOUNT_ID=...
   ```
   Legacy names (`ALPACA_API_KEY_ID`, `ALPACA_API_SECRET_KEY`,
   `ALPACA_BASE_URL`, `PUBLIC_API_KEY`) are also accepted as fallbacks.

2. Install deps:
   ```
   pip install -r athena_protocol/blaze/requirements.txt
   ```

3. One-click launch (from `athena_protocol/`):
   ```
   START_BLAZE.bat
   ```

   This opens three cmd windows (brain, health monitor, dashboard API) and a browser to `http://localhost:8001`.

4. Or launch pieces individually from repo root:
   ```
   python -m athena_protocol.blaze.blaze_brain --strategy noop
   python -m athena_protocol.blaze.monitoring.blaze_health --cadence 10
   uvicorn athena_protocol.blaze.monitoring.blaze_api:app --port 8001
   ```

## Adding a real strategy

The scaffold ships with `noop_strategy.py` which returns no signals. When you're ready:

1. Create `athena_protocol/blaze/strategy/<name>_strategy.py`
2. Define a class `<Name>Strategy` (e.g. `LeveragedMomentumStrategy`) with:
   - `name` class attribute (e.g. `"leveraged_momentum"`)
   - `evaluate(self, snapshot: MarketSnapshot) -> List[Signal]` method
   - Optional `status(self) -> dict` method
3. Launch: `python -m athena_protocol.blaze.blaze_brain --strategy <name>`

To promote from signal-only to live execution, edit `blaze_brain.py`'s `_signal_loop` to call `self.public_client.place_market_order(...)` instead of only `self.journal.log_signal(...)`. Every order call is automatically rate-limited.

## Files at repo root

BLAZE writes to these paths (all git-ignored via `.gitignore` entries below):

| File | Written by | Purpose |
|---|---|---|
| `blaze_heartbeat.json` | brain | Liveness signal, updated each loop |
| `blaze_status.json` | health monitor | Composite dashboard state |
| `blaze_trades.json` | brain | Trade / signal journal |
| `blaze_rate_override_audit.jsonl` | rate limiter | GME override audit trail |

## What's NOT here (yet)

- Actual Public.com API endpoints (stubs marked `TODO(endpoint)` in `public_client.py`)
- Public.com auth scheme confirmation
- A real trading strategy (only `noop_strategy.py` exists)
- Position management / order-fill reconciliation
- Kill-switch integration with the existing Athena kill-switch

## Testing the rate limiter

```python
from athena_protocol.blaze.execution.rate_limiter import RateLimiter
import time

lim = RateLimiter(rate_hz=10, capacity=10, name="test")

# Drain the bucket
for i in range(10):
    lim.acquire()
print(lim.status())  # tokens_available ~= 0

# 11th call blocks ~100ms
t0 = time.monotonic()
lim.acquire()
print(f"waited {time.monotonic() - t0:.3f}s")  # ~0.1

# GME override
with lim.emergency("test"):
    for i in range(50):
        lim.acquire()  # bypasses limiter, logs each to audit file
print(lim.status())  # total_overrides jumps
```
