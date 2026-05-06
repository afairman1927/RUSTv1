import databento as db
import asyncio
import os


async def run_databento_replay(trader_instance, symbols, start_time, end_time):
    """
    Connects to Databento's Historical API.
    Fetches Friday's data and injects it into Athena's brain.

    Notes:
      - dataset=EQUS.MINI is the consolidated US equities feed (covers NYSE Arca
        SPDRs and NASDAQ-listed ETFs).
      - schema=tbbo gives us trade events tagged action='T' alongside top-of-book
        BBO. mbp-1 is quote-only and never emits trades, so volume/RVOL stays at 0.
      - SymbolMappingMsg records are NOT delivered inline by EQUS.MINI/tbbo; the
        mapping comes from data.mappings (metadata) which we resolve up front.
      - Action is an Enum; compare via .value to avoid silent enum/str mismatch.
    """
    client = db.Historical(os.getenv("DATABENTO_API_KEY"))

    print(f"[DATABENTO] Fetching replay for {len(symbols)} tickers...")
    print(f"[DATABENTO] Timeframe: {start_time} to {end_time}")
    print(f"[DATABENTO] Downloading dataset. This may take a minute...")

    data = client.timeseries.get_range(
        dataset="EQUS.MINI",
        symbols=symbols,
        schema="tbbo",
        start=start_time,
        end=end_time,
    )

    # Resolve instrument_id -> ticker from the symbology metadata.
    instrument_map: dict[int, str] = {}
    for ticker, ranges in (data.mappings or {}).items():
        for r in ranges:
            try:
                instrument_map[int(r["symbol"])] = ticker
            except (ValueError, KeyError, TypeError):
                continue
    print(f"[DATABENTO] Mapped {len(instrument_map)} instruments. Starting injection...")

    trade_total = 0
    quote_total = 0

    for record in data:
        if not isinstance(record, db.MBP1Msg):
            continue

        sym = instrument_map.get(record.instrument_id)
        if not sym:
            continue
        snap = trader_instance.snapshots.get(sym)
        if not snap:
            continue

        # Price + intraday O/H/L (DATABENTO_SMOKE skips refresh_snapshots which
        # normally maintains these from the IB ticker, so we have to do it here).
        if getattr(record, "price", 0) > 0:
            px = record.price / 1e9  # nano-dollars -> dollars
            snap.price = px
            if snap.open_price <= 0:
                snap.open_price = px
            if px > snap.high:
                snap.high = px
            if snap.low <= 0 or px < snap.low:
                snap.low = px

        # Volume + RVOL only on actual trade actions.
        action = getattr(record, "action", None)
        action_value = getattr(action, "value", action)  # enum-safe
        if action_value == "T":
            trade_qty = getattr(record, "size", 0)
            if trade_qty > 0:
                snap.volume += trade_qty
                snap.rvol.update(snap.volume)
                snap.trade_count += 1
                trade_total += 1
        else:
            quote_total += 1

        # Feed the L2 Breath Monitor proxy from top-of-book imbalance.
        levels = getattr(record, "levels", None)
        if levels and len(levels) > 0:
            bid_sz = getattr(levels[0], "bid_sz", 0)
            ask_sz = getattr(levels[0], "ask_sz", 0)
            total = bid_sz + ask_sz
            if total > 0:
                bm = trader_instance.breath_monitors.get(sym)
                if bm:
                    bm.sample((bid_sz - ask_sz) / total)

        # Yield to keep Athena's loops ticking.
        await asyncio.sleep(0.0001)

    print(f"[DATABENTO] Injection complete. trades={trade_total} quotes={quote_total}")
