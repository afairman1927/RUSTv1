"""
VIX Spike/Fade Backtest -- Morning + Afternoon Sessions
---------------------------------------------------------
Analyzes 6 months of 5-min VIX bars for TWO daily opportunity windows:

  MORNING   : Prior close -> 10am spike -> fade by noon
  AFTERNOON : 1pm baseline -> 2pm spike -> fade by 4:15pm
              (VIX options trade 15 min AFTER equity close -- 4:15pm ET)

Client ID: 115
Python 3.14 compatible.
"""

import asyncio
from collections import defaultdict
from datetime import datetime
import os

_loop = asyncio.new_event_loop()
asyncio.set_event_loop(_loop)

import pytz
from dotenv import load_dotenv
from ib_insync import IB, Index, util

util.patchAsyncio()

_orig_wait_for = asyncio.wait_for

async def _safe_wait_for(fut, timeout):
    try:
        return await _orig_wait_for(fut, timeout)
    except RuntimeError as e:
        if "Timeout should be used inside a task" in str(e):
            return await fut
        raise

asyncio.wait_for = _safe_wait_for
load_dotenv()

IB_HOST      = os.getenv("IB_HOST", "127.0.0.1")
IB_PORT      = int(os.getenv("IB_PORT", "4002"))
IB_CLIENT_ID = 115

SPIKE_THRESHOLD_PCT      = 10.0   # Morning: % move required from prior close
AFTERNOON_SPIKE_THRESHOLD = 5.0    # Afternoon: lower bar -- moves are smaller
WIN_REVERSION_PCT         = 50.0   # "Win" = gave back >= this % of the spike
LOOKBACK                  = "6 M"
POST_CLOSE_TRIGGER_PCT    = 1.0    # 4:15pm move threshold for the put signal

EST = pytz.timezone("US/Eastern")


def bar_time_est(bar) -> datetime:
    dt = bar.date
    if isinstance(dt, datetime):
        if dt.tzinfo is None:
            dt = pytz.utc.localize(dt)
        return dt.astimezone(EST)
    return datetime(dt.year, dt.month, dt.day, tzinfo=EST)


def find_bar_at(day_bars: list, hour: int, minute: int):
    """First bar AT or AFTER hour:minute ET."""
    for b in day_bars:
        t = bar_time_est(b)
        if t.hour > hour or (t.hour == hour and t.minute >= minute):
            return b
    return None


def find_bar_before(day_bars: list, hour: int, minute: int):
    """Last bar BEFORE hour:minute ET."""
    result = None
    for b in day_bars:
        t = bar_time_est(b)
        if t.hour < hour or (t.hour == hour and t.minute < minute):
            result = b
    return result


def rev_pct(level_at_check, baseline, spike_level):
    """How much of the spike was given back by 'check' time."""
    move = spike_level - baseline
    if move == 0:
        return None
    return (spike_level - level_at_check) / move * 100.0


def print_section(title):
    print(f"\n{'='*66}")
    print(f"  {title}")
    print(f"{'='*66}")


def print_table(spike_days, columns):
    """Print a day-by-day table. columns = list of (header, key, width)."""
    header = "  " + "  ".join(f"{h:>{w}}" for h, _, w in columns)
    print(f"\n  {'-'*62}")
    print(header)
    print(f"  {'-'*62}")
    for d in spike_days:
        row = "  "
        for h, key, w in columns:
            v = d.get(key)
            if v is None:
                row += f"{'N/A':>{w}}  "
            elif isinstance(v, float) and key.startswith("rev"):
                row += f"{v:>+{w}.1f}%  "
            elif isinstance(v, float):
                row += f"{v:>{w}.2f}  "
            else:
                row += f"{str(v):<{w}}  "
        print(row)


async def run_backtest():
    ib = IB()

    print("=" * 66)
    print("  VIX SPIKE/FADE BACKTEST  |  6 Months  |  Morning + Afternoon")
    print(f"  Spike threshold : {SPIKE_THRESHOLD_PCT:.0f}%+ move from baseline")
    print(f"  Win definition  : {WIN_REVERSION_PCT:.0f}%+ of spike given back")
    print("=" * 66)

    try:
        await ib.connectAsync(IB_HOST, IB_PORT, clientId=IB_CLIENT_ID, timeout=0)
        print(f"[BACKTEST] Connected to {IB_HOST}:{IB_PORT}")
    except Exception as e:
        print(f"[BACKTEST] Connection failed: {e}")
        return

    vix = Index("VIX", "CBOE")
    qualified = await ib.qualifyContractsAsync(vix)
    if not qualified:
        print("[BACKTEST] Could not qualify VIX index.")
        ib.disconnect()
        return

    print(f"[BACKTEST] Pulling {LOOKBACK} of 5-min VIX bars (useRTH=False to capture 4:15pm)...")
    try:
        bars = await ib.reqHistoricalDataAsync(
            vix,
            endDateTime="",
            durationStr=LOOKBACK,
            barSizeSetting="5 mins",
            whatToShow="TRADES",
            useRTH=False,   # <<< captures full session including 4:00-4:15pm
        )
    except Exception as e:
        print(f"[BACKTEST] Data request failed: {e}")
        ib.disconnect()
        return

    ib.disconnect()

    if not bars:
        print("[BACKTEST] No bars returned.")
        return

    print(f"[BACKTEST] {len(bars)} bars received. Analyzing...")

    # Group by date, RTH bars only (9:30am - 4:15pm)
    bars_by_date = defaultdict(list)
    for b in bars:
        t = bar_time_est(b)
        if 9 <= t.hour <= 16:
            bars_by_date[t.date()].append(b)

    sorted_dates = sorted(bars_by_date.keys())

    # =========================================================================
    # MORNING SESSION: Prior close -> 10am spike -> fade tracking
    # =========================================================================
    morning_spikes = []
    total_days = 0

    for i, dk in enumerate(sorted_dates):
        if i == 0:
            continue
        prior_bars = bars_by_date[sorted_dates[i - 1]]
        if not prior_bars:
            continue
        prior_close = prior_bars[-1].close

        today = bars_by_date[dk]
        b_10am = find_bar_at(today, 10, 0)
        if not b_10am:
            continue

        total_days += 1
        vix_10am = b_10am.close
        spk = (vix_10am - prior_close) / prior_close * 100.0
        if spk < SPIKE_THRESHOLD_PCT:
            continue

        b_1030 = find_bar_at(today, 10, 30)
        b_1100 = find_bar_at(today, 11, 0)
        b_1130 = find_bar_at(today, 11, 30)
        b_12pm = find_bar_at(today, 12, 0)

        morning_spikes.append({
            "date":       dk,
            "baseline":   prior_close,
            "spike_lvl":  vix_10am,
            "spike_pct":  spk,
            "rev_1030":   rev_pct(b_1030.close if b_1030 else None, prior_close, vix_10am),
            "rev_1100":   rev_pct(b_1100.close if b_1100 else None, prior_close, vix_10am),
            "rev_1130":   rev_pct(b_1130.close if b_1130 else None, prior_close, vix_10am),
            "rev_12pm":   rev_pct(b_12pm.close if b_12pm else None, prior_close, vix_10am),
        })

    # =========================================================================
    # AFTERNOON SESSION: 1pm baseline -> 2pm spike -> fade to 4:15pm
    # =========================================================================
    afternoon_spikes = []

    for dk in sorted_dates:
        today = bars_by_date[dk]

        b_1pm  = find_bar_at(today, 13, 0)
        b_2pm  = find_bar_at(today, 14, 0)
        if not b_1pm or not b_2pm:
            continue

        vix_1pm = b_1pm.close
        vix_2pm = b_2pm.close
        spk = (vix_2pm - vix_1pm) / vix_1pm * 100.0
        if spk < AFTERNOON_SPIKE_THRESHOLD:
            continue

        b_230  = find_bar_at(today, 14, 30)
        b_300  = find_bar_at(today, 15, 0)
        b_330  = find_bar_at(today, 15, 30)
        b_400  = find_bar_at(today, 16, 0)
        b_415  = find_bar_at(today, 16, 15)

        afternoon_spikes.append({
            "date":      dk,
            "baseline":  vix_1pm,
            "spike_lvl": vix_2pm,
            "spike_pct": spk,
            "rev_230":   rev_pct(b_230.close if b_230 else None, vix_1pm, vix_2pm),
            "rev_300":   rev_pct(b_300.close if b_300 else None, vix_1pm, vix_2pm),
            "rev_330":   rev_pct(b_330.close if b_330 else None, vix_1pm, vix_2pm),
            "rev_400":   rev_pct(b_400.close if b_400 else None, vix_1pm, vix_2pm),
            "rev_415":   rev_pct(b_415.close if b_415 else None, vix_1pm, vix_2pm),
        })

    # =========================================================================
    # SLINGSHOT CALL SIGNAL: VIX breaks below prior day low -> snaps back up
    # Logic: when VIX undercuts yesterday's low intraday, crowded short-vol
    # traders get trapped. Any catalyst reverses it hard. BUY CALLS.
    # We measure how far it bounced within 30/60/90 minutes of the breakdown.
    # Also flag ES divergence: if VIX breaks low but ES is NOT at highs,
    # that's the fat-pitch version (vol is irrationally cheap).
    # =========================================================================
    slingshot_calls = []
    SLINGSHOT_BREAK_PCT = 0.5  # VIX must break at least 0.5% below prior low to qualify

    for i, dk in enumerate(sorted_dates):
        if i == 0:
            continue
        prior_bars = bars_by_date[sorted_dates[i - 1]]
        if not prior_bars:
            continue

        prior_day_low   = min(b.low for b in prior_bars)
        prior_day_close = prior_bars[-1].close

        today = bars_by_date[dk]
        if len(today) < 4:
            continue

        # Scan each bar for a break below prior day's low
        trigger_bar  = None
        trigger_time = None
        trigger_vix  = None

        for b in today:
            t = bar_time_est(b)
            # Only look during regular session, not first 5 mins (avoid gap noise)
            if not (9 <= t.hour <= 15 and not (t.hour == 9 and t.minute < 35)):
                continue
            break_pct = (prior_day_low - b.low) / prior_day_low * 100.0
            if break_pct >= SLINGSHOT_BREAK_PCT:
                trigger_bar  = b
                trigger_time = t
                trigger_vix  = b.low
                break

        if not trigger_bar:
            continue

        # Measure recovery from the breakdown bar forward
        trigger_idx = today.index(trigger_bar)
        bars_after  = today[trigger_idx:]

        def bars_out(n_bars):
            idx = trigger_idx + n_bars
            return today[idx] if idx < len(today) else None

        b_30m = bars_out(6)   # ~30 min (6 x 5-min bars)
        b_60m = bars_out(12)  # ~60 min
        b_90m = bars_out(18)  # ~90 min

        # Recovery pct: how much of the breakdown did VIX recover?
        # A full recovery = 100%, meaning VIX is back at prior_day_low
        def recovery_pct(bar):
            if bar is None or trigger_vix is None:
                return None
            if prior_day_low - trigger_vix == 0:
                return None
            return (bar.close - trigger_vix) / (prior_day_low - trigger_vix) * 100.0

        # Session high AFTER trigger (max slingshot potential) = call exit / put entry
        peak_bar   = max(bars_after, key=lambda b: b.high, default=None)
        peak_vix   = peak_bar.high   if peak_bar else None
        peak_time  = bar_time_est(peak_bar).strftime("%H:%M") if peak_bar else None
        peak_abs_idx = (trigger_idx + bars_after.index(peak_bar)) if peak_bar and peak_bar in bars_after else None

        max_bounce_pct = None
        if peak_vix and trigger_vix and (prior_day_low - trigger_vix) != 0:
            max_bounce_pct = (peak_vix - trigger_vix) / (prior_day_low - trigger_vix) * 100.0

        # -- Phase 2: Crash from peak (PUT opportunity) --
        # How far does VIX drop from the spike top, 30/60/90 min after the peak?
        def peak_bars_out(n_bars):
            if peak_abs_idx is None:
                return None
            idx = peak_abs_idx + n_bars
            return today[idx] if idx < len(today) else None

        pb_30m = peak_bars_out(6)
        pb_60m = peak_bars_out(12)
        pb_90m = peak_bars_out(18)
        session_close_bar = today[-1] if today else None

        # crash_pct: % of the original spike (trigger->peak) that was given back
        # 100% = full round-trip back to trigger level. >100% = overshot on the way back down
        def crash_pct(bar):
            if bar is None or peak_vix is None or trigger_vix is None:
                return None
            if peak_vix - trigger_vix == 0:
                return None
            return (peak_vix - bar.close) / (peak_vix - trigger_vix) * 100.0

        # Absolute drop from peak as % of peak (raw put P&L proxy)
        def abs_peak_drop(bar):
            if bar is None or peak_vix is None or peak_vix == 0:
                return None
            return (peak_vix - bar.close) / peak_vix * 100.0

        slingshot_calls.append({
            "date":            dk,
            "prior_low":       prior_day_low,
            "trigger_time":    trigger_time.strftime("%H:%M"),
            "trigger_vix":     trigger_vix,
            "break_pct":       (prior_day_low - trigger_vix) / prior_day_low * 100.0,
            # Phase 1: Call (bounce from trigger)
            "rec_30m":         recovery_pct(b_30m),
            "rec_60m":         recovery_pct(b_60m),
            "rec_90m":         recovery_pct(b_90m),
            "max_bounce_pct":  max_bounce_pct,
            # Phase 2: Put (crash from peak)
            "peak_vix":        peak_vix,
            "peak_time":       peak_time,
            "crash_30m":       crash_pct(pb_30m),
            "crash_60m":       crash_pct(pb_60m),
            "crash_90m":       crash_pct(pb_90m),
            "crash_close":     crash_pct(session_close_bar),
            "abs_drop_30m":    abs_peak_drop(pb_30m),
            "abs_drop_60m":    abs_peak_drop(pb_60m),
            "abs_drop_close":  abs_peak_drop(session_close_bar),
        })

    # =========================================================================
    # 4:00-4:15pm WINDOW: Did VIX move in the 15 min after equity close?
    # =========================================================================
    post_close_moves = []
    for dk in sorted_dates:
        today = bars_by_date[dk]
        b_400 = find_bar_before(today, 16, 5)   # last bar AT or before 4pm
        b_415 = find_bar_at(today, 16, 10)       # first bar after 4:10pm
        if not b_400 or not b_415:
            continue
        move = (b_415.close - b_400.close) / b_400.close * 100.0
        post_close_moves.append({
            "date": dk,
            "vix_400": b_400.close,
            "vix_415": b_415.close,
            "move_pct": move,
        })

    # =========================================================================
    # PRINT RESULTS
    # =========================================================================

    def summarize(spikes, checkpoints):
        """Print win rate table for a set of spike days."""
        n = len(spikes)
        if n == 0:
            print("  No spike days found.")
            return
        for label, key in checkpoints:
            valid = [d for d in spikes if d.get(key) is not None]
            wins  = [d for d in valid if d[key] >= WIN_REVERSION_PCT]
            avg   = sum(d[key] for d in valid) / len(valid) if valid else 0.0
            wr    = len(wins) / len(valid) * 100.0 if valid else 0.0
            print(f"    {label:<14}: {len(wins)}/{len(valid)} = {wr:.1f}%   avg reversion: {avg:.1f}%")

        blowups = [d for d in spikes if d.get(checkpoints[-1][1]) is not None
                   and d[checkpoints[-1][1]] < 0]
        print(f"\n  [!] TAIL RISK (VIX kept going by final checkpoint): {len(blowups)}/{n}")
        for d in blowups:
            key = checkpoints[-1][1]
            print(f"      {d['date']}  spike={d['spike_pct']:.1f}%  final_rev={d[key]:.1f}%")

    # -- Morning --
    print_section(f"MORNING SESSION  (Prior Close -> 10am Spike -> Fade by Noon)")
    print(f"  Trading days: {total_days}  |  Spike days (>={SPIKE_THRESHOLD_PCT:.0f}%): {len(morning_spikes)}")
    print(f"\n  Win Rate (>={WIN_REVERSION_PCT:.0f}% of spike given back):")
    summarize(morning_spikes, [
        ("By 10:30am", "rev_1030"),
        ("By 11:00am", "rev_1100"),
        ("By 11:30am", "rev_1130"),
        ("By 12:00pm", "rev_12pm"),
    ])
    print_table(morning_spikes, [
        ("Date",    "date",      12),
        ("Baseline","baseline",   8),
        ("10am",    "spike_lvl",  6),
        ("Spk%",    "spike_pct",  5),
        ("1030Rev", "rev_1030",   7),
        ("1100Rev", "rev_1100",   7),
        ("1130Rev", "rev_1130",   7),
        ("12pmRev",  "rev_12pm",  7),
    ])

    # -- Afternoon --
    print_section(f"AFTERNOON SESSION  (1pm Baseline -> 2pm Spike -> Fade to 4:15pm)")
    print(f"  Spike days (>={AFTERNOON_SPIKE_THRESHOLD:.0f}% from 1pm to 2pm): {len(afternoon_spikes)}")
    print(f"\n  Win Rate (>={WIN_REVERSION_PCT:.0f}% of spike given back):")
    summarize(afternoon_spikes, [
        ("By 2:30pm", "rev_230"),
        ("By 3:00pm", "rev_300"),
        ("By 3:30pm", "rev_330"),
        ("By 4:00pm", "rev_400"),
        ("By 4:15pm", "rev_415"),
    ])
    print_table(afternoon_spikes, [
        ("Date",   "date",       12),
        ("1pm",    "baseline",    6),
        ("2pm",    "spike_lvl",   6),
        ("Spk%",   "spike_pct",   5),
        ("230Rev", "rev_230",     7),
        ("300Rev", "rev_300",     7),
        ("330Rev", "rev_330",     7),
        ("400Rev", "rev_400",     7),
        ("415Rev", "rev_415",     7),
    ])

    # -- 4:00-4:15 window -- DEEP ANALYSIS
    print_section("4:00-4:15pm PUT SIGNAL  (VIX move after equity market closes)")
    if post_close_moves:
        n_total_pc = len(post_close_moves)
        moves = [d["move_pct"] for d in post_close_moves]
        abs_moves = [abs(m) for m in moves]
        avg_abs = sum(abs_moves) / n_total_pc

        up_moves  = [d for d in post_close_moves if d["move_pct"] >= POST_CLOSE_TRIGGER_PCT]
        dn_moves  = [d for d in post_close_moves if d["move_pct"] <= -POST_CLOSE_TRIGGER_PCT]
        flat      = [d for d in post_close_moves if abs(d["move_pct"]) < POST_CLOSE_TRIGGER_PCT]

        # Break down by VIX regime at 4:00pm
        high_vix  = [d for d in post_close_moves if d["vix_400"] >= 20]  # elevated fear
        low_vix   = [d for d in post_close_moves if d["vix_400"] < 20]

        def down_rate(subset):
            if not subset: return 0.0, 0
            dn = [d for d in subset if d["move_pct"] <= -POST_CLOSE_TRIGGER_PCT]
            return len(dn) / len(subset) * 100.0, len(dn)

        hv_rate, hv_dn = down_rate(high_vix)
        lv_rate, lv_dn = down_rate(low_vix)

        print(f"  Days analyzed              : {n_total_pc}")
        print(f"  Avg absolute move          : {avg_abs:.2f}%")
        print(f"  Flat (<{POST_CLOSE_TRIGGER_PCT:.0f}% move)           : {len(flat)} days ({len(flat)/n_total_pc*100:.1f}%)")
        print(f"  VIX UP  >={POST_CLOSE_TRIGGER_PCT:.0f}%              : {len(up_moves)} days ({len(up_moves)/n_total_pc*100:.1f}%)")
        print(f"  VIX DOWN >={POST_CLOSE_TRIGGER_PCT:.0f}% (PUT signal): {len(dn_moves)} days ({len(dn_moves)/n_total_pc*100:.1f}%)")

        print(f"\n  PUT Signal Win Rate by VIX Regime at 4:00pm:")
        print(f"    VIX >= 20 (elevated) : {hv_dn}/{len(high_vix)} days DOWN = {hv_rate:.1f}%  <-- your fat pitch")
        print(f"    VIX <  20 (calm)     : {lv_dn}/{len(low_vix)} days DOWN = {lv_rate:.1f}%")

        # Distribution buckets
        buckets = [
            ("<-3%",   [d for d in post_close_moves if d["move_pct"] < -3.0]),
            ("-3 to -2",[d for d in post_close_moves if -3.0 <= d["move_pct"] < -2.0]),
            ("-2 to -1",[d for d in post_close_moves if -2.0 <= d["move_pct"] < -1.0]),
            ("-1 to 0", [d for d in post_close_moves if -1.0 <= d["move_pct"] < 0.0]),
            ("0 to +1", [d for d in post_close_moves if  0.0 <= d["move_pct"] < 1.0]),
            (">+1%",    [d for d in post_close_moves if d["move_pct"] >= 1.0]),
        ]
        print(f"\n  Move Distribution (4:00-4:15pm):")
        for label, bucket in buckets:
            bar = '#' * len(bucket)
            print(f"    {label:>10} : {len(bucket):>3} days  {bar}")

        print(f"\n  All days with >={POST_CLOSE_TRIGGER_PCT:.0f}% move (PUT opportunities in bold direction):")
        sorted_moves = sorted(post_close_moves, key=lambda d: d["move_pct"])
        sig_moves = [d for d in sorted_moves if abs(d["move_pct"]) >= POST_CLOSE_TRIGGER_PCT]
        print(f"  {'Date':<12} {'@4:00':>7} {'@4:15':>7} {'Move%':>8}  Signal")
        print(f"  {'-'*48}")
        for d in sig_moves:
            signal = "PUT  <<<" if d["move_pct"] <= -POST_CLOSE_TRIGGER_PCT else "CALL"
            print(f"  {str(d['date']):<12} {d['vix_400']:>7.2f} {d['vix_415']:>7.2f} {d['move_pct']:>+7.2f}%  {signal}")
    else:
        print("  No post-close bar data. Try VIX futures (/VX) for extended hours.")

    # -- Slingshot CALL signal --
    print_section("SLINGSHOT CALL SIGNAL  (VIX breaks prior day low -> snap-back)")
    print(f"  Logic: VIX breaks >={SLINGSHOT_BREAK_PCT:.1f}% below yesterday's low intraday.")
    print(f"  Short-vol crowd gets trapped. Any catalyst fires the slingshot. BUY CALLS.")
    n_sl = len(slingshot_calls)
    print(f"  Trigger days found : {n_sl} out of {len(sorted_dates) - 1} ({n_sl/(len(sorted_dates)-1)*100:.1f}% of days)")

    if slingshot_calls:
        def sl_win(key, threshold=100.0):
            valid = [d for d in slingshot_calls if d.get(key) is not None]
            wins  = [d for d in valid if d[key] >= threshold]
            avg   = sum(d[key] for d in valid) / len(valid) if valid else 0.0
            return len(wins), len(valid), avg

        w30, v30, a30 = sl_win("rec_30m")
        w60, v60, a60 = sl_win("rec_60m")
        w90, v90, a90 = sl_win("rec_90m")
        wmax, vmax, amax = sl_win("max_bounce_pct")

        print(f"\n  -- PHASE 1: CALL (bounce from breakdown) --")
        print(f"  Full Recovery Rate (VIX gets back to prior day low):")
        print(f"    Within 30 min : {w30}/{v30} = {w30/v30*100:.1f}%   avg bounce: {a30:.1f}%")
        print(f"    Within 60 min : {w60}/{v60} = {w60/v60*100:.1f}%   avg bounce: {a60:.1f}%")
        print(f"    Within 90 min : {w90}/{v90} = {w90/v90*100:.1f}%   avg bounce: {a90:.1f}%")
        print(f"    Session max   : {wmax}/{vmax} = {wmax/vmax*100:.1f}%   avg max bounce: {amax:.1f}%")

        fat_pitches = [d for d in slingshot_calls
                       if d["break_pct"] >= 1.0 and d.get("max_bounce_pct", 0) and d["max_bounce_pct"] >= 150]
        print(f"\n  Fat Pitch days (break >1% + bounce >150%): {len(fat_pitches)}")

        # -- Phase 2: PUT on the crash from peak --
        cw30, cv30, ca30 = sl_win("crash_30m", 50.0)
        cw60, cv60, ca60 = sl_win("crash_60m", 50.0)
        cw90, cv90, ca90 = sl_win("crash_90m", 50.0)
        cwcl, cvcl, cacl = sl_win("crash_close", 50.0)

        valid_drop = [d for d in slingshot_calls if d.get("abs_drop_close") is not None]
        avg_abs_drop = sum(d["abs_drop_close"] for d in valid_drop) / len(valid_drop) if valid_drop else 0.0

        print(f"\n  -- PHASE 2: PUT (crash from slingshot peak) --")
        print(f"  Win Rate (>=50% of spike given back from peak):")
        print(f"    Within 30 min : {cw30}/{cv30} = {cw30/cv30*100:.1f}%   avg crash: {ca30:.1f}%")
        print(f"    Within 60 min : {cw60}/{cv60} = {cw60/cv60*100:.1f}%   avg crash: {ca60:.1f}%")
        print(f"    Within 90 min : {cw90}/{cv90} = {cw90/cv90*100:.1f}%   avg crash: {ca90:.1f}%")
        print(f"    By session end: {cwcl}/{cvcl} = {cwcl/cvcl*100:.1f}%   avg crash: {cacl:.1f}%")
        print(f"  Avg raw VIX drop from peak to close: {avg_abs_drop:.2f}%")

        # Combined trade days: both call AND put fired same day
        both_fired = [d for d in slingshot_calls
                      if d.get("max_bounce_pct", 0) and d["max_bounce_pct"] >= 100
                      and d.get("crash_close", 0) and d["crash_close"] >= 50]
        print(f"\n  FULL CYCLE days (call bounced + put crashed): {len(both_fired)}/{len(slingshot_calls)}")

        # Day-by-day table: Phase 1 + Phase 2
        print(f"\n  {'Date':<12} {'Trig@':>5} {'TrigVIX':>8} {'Peak@':>6} {'PeakVIX':>8} {'CallMax':>8} {'Cr30':>7} {'Cr60':>7} {'CrCls':>7}")
        print(f"  {'-'*80}")
        for d in slingshot_calls:
            def pf(v): return f"{v:>+.0f}%" if v is not None else "  N/A"
            fat = " *" if d["break_pct"] >= 1.0 and d.get("max_bounce_pct", 0) and d["max_bounce_pct"] >= 150 else ""
            print(
                f"  {str(d['date']):<12}"
                f" {d['trigger_time']:>5}"
                f" {d['trigger_vix']:>8.2f}"
                f" {str(d['peak_time'] or 'N/A'):>6}"
                f" {d['peak_vix']:>8.2f}"
                f" {pf(d['max_bounce_pct']):>8}"
                f" {pf(d['crash_30m']):>7}"
                f" {pf(d['crash_60m']):>7}"
                f" {pf(d['crash_close']):>7}"
                f"{fat}"
            )
        print(f"  * = Fat Pitch (>1% break + >150% bounce)")
    else:
        print("  No slingshot trigger days found in the period.")

    print(f"\n  SIGNAL SUMMARY (6 months):")
    print(f"  Morning PUT  (10am spike fade)              :  {len(morning_spikes)} days")
    print(f"  Afternoon PUT (2pm spike to 4pm fade)       :  {len(afternoon_spikes)} days")
    print(f"  EOD PUT      (4:15pm mechanical dehedge)    :  {len([d for d in post_close_moves if d['move_pct'] <= -POST_CLOSE_TRIGGER_PCT])} days")
    print(f"  Slingshot CALL (prior low breakdown)        :  {len(slingshot_calls)} days")
    print(f"  Slingshot CALL + PUT cycle (full round trip):  {len([d for d in slingshot_calls if d.get('max_bounce_pct',0) and d['max_bounce_pct']>=100 and d.get('crash_close',0) and d['crash_close']>=50])} days")

    print(f"\n{'='*66}")



async def main():
    await run_backtest()


if __name__ == "__main__":
    try:
        _loop.run_until_complete(_loop.create_task(main()))
    except KeyboardInterrupt:
        print("\n[BACKTEST] Interrupted.")
    finally:
        _loop.close()
