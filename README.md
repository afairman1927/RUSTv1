# Athena Protocol Local Runner

This repo contains two separate pieces of the Athena pipeline:

- `athena_protocol/brain/sector_volatility_screener.py`: finds the most volatile sector, then ranks equities by volatility, relative volume, and market cap.
- `athena_protocol/brain/live_alpaca_engine.py`: consumes Alpaca market data, filters contracts, and emits UDP trade signals.
- `athena_protocol/sniper/src/main.rs`: lightweight UDP listener for observing signals.
- `athena_protocol/sniper/alpaca_paper_sniper.py`: submits confirmed paper orders to Alpaca.
- `athena_protocol/sniper/public_sniper.py`: optional execution path for sending confirmed orders to Public.com.

## What works now

- Live Alpaca stock quotes for the underlying are used to maintain RSI.
- Live Alpaca option quotes are consumed from the correct options websocket feed.
- Option symbols are bootstrapped from Alpaca's option chain snapshot endpoint before subscribing.
- The brain emits normalized UDP packets in the format `BUY,SYMBOL,LIMIT,CONFIDENCE,TIMESTAMP`.
- An optional screener can auto-select the underlying by choosing the most volatile sector and then ranking stocks by volatility, relative volume, and market cap.

## Prerequisites

- Python 3.11+
- Rust toolchain if you want the Rust sniper
- Alpaca market data credentials with access to the `opra` feed

Install the Python dependencies:

```powershell
pip install -r athena_protocol\requirements.txt
```

Create your env file:

```powershell
Copy-Item .env.example .env
```

Then fill in at least:

- `ALPACA_API_KEY`
- `ALPACA_SECRET_KEY`
- `ALPACA_DATA_FEED=opra`

Optional screener settings:

- `ATHENA_USE_SECTOR_SCREENER=true`
- `ATHENA_TOP_SECTORS=3`
- `ATHENA_MIN_RELATIVE_VOLUME=1.5`
- `ATHENA_MIN_MARKET_CAP=200000000`

## Run it

Start the sniper first.

Preview the screener output:

```powershell
python athena_protocol\brain\sector_volatility_screener.py
```

Observation-only sniper:

```powershell
cargo run --manifest-path athena_protocol\sniper\Cargo.toml
```

Manual execution sniper for Public.com:

```powershell
python athena_protocol\sniper\public_sniper.py
```

Manual paper-trading sniper for Alpaca:

```powershell
python athena_protocol\sniper\alpaca_paper_sniper.py
```

Start the live brain in a second terminal:

```powershell
python athena_protocol\brain\live_alpaca_engine.py
```

## Important notes

- The Rust sniper currently logs signals only. It does not place broker orders.
- `alpaca_paper_sniper.py` is the current execution path for Alpaca paper trading.
- `public_sniper.py` remains available for the future `Public.com` execution path.
- Alpaca option streaming requires the correct feed entitlement. If your account does not have OPRA access, set `ALPACA_DATA_FEED=indicative` for testing.
- Alpaca options streaming does not allow wildcard option quote subscriptions, so the brain loads a filtered contract list before subscribing.
- The screener filters out anything below `$200M` market cap and requires relative volume above `1.5x` by default.
- The live screener now evaluates the top `ATHENA_TOP_SECTORS` sectors instead of only the single hottest sector.
