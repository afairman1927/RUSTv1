#!/usr/bin/env python3
"""
S007 - Realised forward outcomes of `to: TRIGGER` events.

Reconstructs what actually happened after each mean-reversion TRIGGER by joining
the trigger log against an independent daily price panel built from the archived
SCREENER reports.

Read-only outside this study directory. Writes only data_manifest.json and
results.json beside itself.

    python3 analyze.py              # run the study
    python3 analyze.py --self-test  # unit-test the outcome maths, no I/O

Pre-registration: PREREG.md (same directory). Bar = one trading day; see PREREG.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import statistics as st
import sys
from datetime import date as Date, datetime, timezone
from pathlib import Path

try:
    import zoneinfo
    ET = zoneinfo.ZoneInfo("America/New_York")
except Exception:                                    # pragma: no cover
    ET = timezone.utc

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]                               # .../RUSTv2
SCREENER_GLOB = "reports/SCREENER/*/*/*_SCREENER.json"
TRIGGERS = ROOT / "mean_reversion_triggers.jsonl"
JOURNAL = ROOT / "mean_reversion_journal.jsonl"

SEED = 20260831
BOOT = 10_000
MIN_N_FOR_VERDICT = 100                              # PREREG: INCONCLUSIVE below this
KILL_THRESHOLD = -0.5                                # pp
CI = 0.90


# --------------------------------------------------------------------------
# small stats helpers (no numpy dependency - this must run anywhere)
# --------------------------------------------------------------------------
def pct(xs, p):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * p
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return xs[int(k)]
    return xs[lo] * (hi - k) + xs[hi] * (k - lo)


def describe(xs):
    xs = [x for x in xs if x is not None]
    if not xs:
        return {"n": 0}
    return {
        "n": len(xs),
        "mean": round(st.mean(xs), 4),
        "median": round(st.median(xs), 4),
        "sd": round(st.pstdev(xs), 4) if len(xs) > 1 else 0.0,
        "p05": round(pct(xs, .05), 4), "p25": round(pct(xs, .25), 4),
        "p75": round(pct(xs, .75), 4), "p95": round(pct(xs, .95), 4),
        "min": round(min(xs), 4), "max": round(max(xs), 4),
    }


def date_cluster_bootstrap(rows, key, stat="mean", n=BOOT, seed=SEED, ci=CI):
    """Resample whole ET dates with replacement. Carries same-day cross-sectional
    correlation and the overlap between adjacent triggers' windows."""
    by_date = {}
    for r in rows:
        v = r.get(key)
        if v is not None:
            by_date.setdefault(r["entry_date"], []).append(v)
    dates = sorted(by_date)
    if len(dates) < 3:
        return {"n_dates": len(dates), "point": None, "lo": None, "hi": None}
    flat = [v for d in dates for v in by_date[d]]
    point = st.mean(flat) if stat == "mean" else st.median(flat)
    rng = random.Random(seed)
    draws = []
    for _ in range(n):
        vals = []
        for _ in range(len(dates)):
            vals.extend(by_date[dates[rng.randrange(len(dates))]])
        if vals:
            draws.append(st.mean(vals) if stat == "mean" else st.median(vals))
    a = (1 - ci) / 2
    return {"n_obs": len(flat), "n_dates": len(dates), "point": round(point, 4),
            "lo": round(pct(draws, a), 4), "hi": round(pct(draws, 1 - a), 4),
            "ci": ci, "draws": n}


def boot_rate(rows, key, n=BOOT, seed=SEED, ci=CI):
    """Date-clustered bootstrap for a 0/1 rate."""
    return date_cluster_bootstrap(rows, key, "mean", n, seed, ci)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------
# stage 1 - panel
# --------------------------------------------------------------------------
def load_panel():
    """Daily price panel from archived SCREENER reports.

    Returns (panel, generated_at, trading_days, all_days) where
    panel[date][symbol] = full ranking row.
    """
    files = sorted(ROOT.glob(SCREENER_GLOB))
    panel, gen = {}, {}
    for f in files:
        d = json.loads(f.read_text(encoding="utf-8"))
        day = f.name.split("_")[0]
        panel[day] = {r["symbol"]: r for r in d.get("rankings", [])}
        gen[day] = d.get("generated_at")
    all_days = sorted(panel)
    trading = [d for d in all_days
               if Date(*map(int, d.split("-"))).weekday() < 5]
    return panel, gen, trading, all_days, files


def measurement_error(panel, all_days):
    """Two independent estimates of per-observation noise in `last_price`.

    (1) Saturday->Sunday: market shut across the whole span, true change is 0.
    (2) The m20 identity 20*(m20_t - m20_{t-1}) = close_t - close_{t-20}, exact
        by construction of a 20-period mean, checked against the panel.
    """
    def wd(s):
        return Date(*map(int, s.split("-"))).weekday()

    satsun, anywknd = [], []
    for i in range(1, len(all_days)):
        a, b = all_days[i - 1], all_days[i]
        for k, ra in panel[a].items():
            rb = panel[b].get(k)
            if not rb or not ra.get("last_price"):
                continue
            ch = (rb["last_price"] - ra["last_price"]) / ra["last_price"] * 100
            if wd(b) >= 5:
                anywknd.append(ch)
                if wd(a) == 5 and wd(b) == 6:
                    satsun.append(ch)

    trading = [d for d in all_days if wd(d) < 5]
    resid = []
    for s in panel[trading[0]]:
        for i in range(20, len(trading)):
            t, tm1, tm20 = trading[i], trading[i - 1], trading[i - 20]
            try:
                mt = panel[t][s]["target_price"]; mp = panel[tm1][s]["target_price"]
                ct = panel[t][s]["last_price"];   c20 = panel[tm20][s]["last_price"]
            except KeyError:
                continue
            if not (mt and mp and ct and c20):
                continue
            resid.append((20 * (mt - mp) - (ct - c20)) / ct * 100)

    # daily-bar-cache integrity: target_price must be frozen across weekends
    frozen_ok = frozen_tot = 0
    for i in range(1, len(all_days)):
        a, b = all_days[i - 1], all_days[i]
        if wd(b) < 5:
            continue
        for k, ra in panel[a].items():
            rb = panel[b].get(k)
            if rb and ra.get("target_price"):
                frozen_tot += 1
                frozen_ok += (ra["target_price"] == rb["target_price"])

    sd_wknd = st.pstdev(satsun) if len(satsun) > 1 else 0.0
    sd_res = st.pstdev(resid) if len(resid) > 1 else 0.0
    return {
        "note": "Both estimates measure noise in the panel's `last_price` field. "
                "The true Sat->Sun price change is exactly zero (market shut); the "
                "m20 identity is exact by construction of a 20-period mean.",
        "weekend_satsun": describe(satsun),
        "weekend_any": describe(anywknd),
        "weekend_frac_abs_gt_1pct": round(
            sum(1 for v in satsun if abs(v) > 1) / len(satsun), 4) if satsun else None,
        "m20_identity_residual": describe(resid),
        "sd_per_obs_from_weekend_pct": round(sd_wknd / math.sqrt(2), 4),
        "sd_per_obs_from_m20_pct": round(sd_res / math.sqrt(2), 4),
        "target_price_frozen_across_weekends": f"{frozen_ok}/{frozen_tot}",
        "daily_bar_cache_sound": frozen_ok == frozen_tot,
    }


# --------------------------------------------------------------------------
# stage 2 - triggers
# --------------------------------------------------------------------------
def session_of(dt_et):
    mins = dt_et.hour * 60 + dt_et.minute
    if dt_et.weekday() >= 5:
        return "WEEKEND"
    if 570 <= mins < 960:                       # 09:30 - 16:00
        return "OPEN10" if mins < 580 else "RTH_REST"
    return "OFF_HOURS"


def load_triggers():
    recs, bad = [], 0
    with open(TRIGGERS, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                recs.append(json.loads(line))
            except Exception:
                bad += 1
    return recs, bad


def build_events(recs, panel, gen, trading):
    """One row per `to: TRIGGER` record, joined to the forward panel."""
    idx = {d: i for i, d in enumerate(trading)}
    gen_dt = {}
    for d in trading:
        try:
            gen_dt[d] = datetime.fromisoformat(gen[d])
        except Exception:
            gen_dt[d] = None

    out = []
    for r in recs:
        if r.get("to") != "TRIGGER":
            continue
        ts = datetime.fromisoformat(r["ts"])
        et = ts.astimezone(ET)
        # entry = first trading day whose snapshot was taken at/after the trigger
        entry_date = None
        for d in trading:
            g = gen_dt.get(d)
            if g is not None and g >= ts:
                entry_date = d
                break
        row = {
            "symbol": r["symbol"], "ts": r["ts"],
            "et": et.strftime("%Y-%m-%d %H:%M:%S"),
            "et_date": et.date().isoformat(),
            "session": session_of(et),
            "rth": session_of(et) in ("RTH_REST", "OPEN10"),
            "side": r.get("side"), "z": r.get("z"),
            "from": r.get("from"),
            "rec_price": r.get("price"), "target": r.get("target"),
            "expected_move_pct": r.get("expected_move_pct"),
            "net_expected_move_pct": r.get("net_expected_move_pct"),
            "cost": r.get("cost_round_trip_pct"),
            "spread_source": r.get("spread_source"),
            "erb": r.get("expected_revert_bars"),
            "hlb": r.get("half_life_bars"),
            "stamped_hit_rate": r.get("hit_rate"),
            "no_go": r.get("no_go"),
            "regime": (r.get("regime") or {}).get("regime"),
            "entry_date": entry_date,
            "status": None,
        }
        if entry_date is None:
            row["status"] = "NO_PANEL_ENTRY"     # trigger after panel ends
            out.append(row)
            continue
        prow = panel.get(entry_date, {}).get(r["symbol"])
        if not prow or not prow.get("last_price"):
            row["status"] = "NO_PANEL_PRICE"
            out.append(row)
            continue
        row["entry_idx"] = idx[entry_date]
        row["panel_price"] = prow["last_price"]
        out.append(row)
    return out


def outcome(row, panel, trading, horizon_key, entry_conv):
    """Forward outcome for one trigger. Mutates nothing; returns a dict."""
    bars = row.get(horizon_key)
    if not bars or bars <= 0:
        return {"status": "NO_HORIZON"}
    H = int(round(bars))
    if H < 1:
        return {"status": "NO_HORIZON"}
    i0 = row.get("entry_idx")
    if i0 is None:
        return {"status": row.get("status") or "NO_ENTRY"}
    if i0 + H > len(trading) - 1:
        return {"status": "CENSORED", "H": H}

    entry = row["panel_price"] if entry_conv == "panel" else row["rec_price"]
    if not entry or entry <= 0:
        return {"status": "NO_ENTRY_PRICE"}
    sgn = 1.0 if row["side"] == "LONG" else -1.0
    tgt = row["target"]

    path, hit_bar = [], None
    for k in range(1, H + 1):
        p = panel[trading[i0 + k]].get(row["symbol"], {}).get("last_price")
        if not p:
            return {"status": "PATH_GAP"}
        path.append(p)
        if hit_bar is None and tgt:
            if (row["side"] == "LONG" and p >= tgt) or \
               (row["side"] == "SHORT" and p <= tgt):
                hit_bar = k

    rets = [sgn * (p - entry) / entry * 100 for p in path]
    upto = hit_bar if hit_bar else H
    mae = min(rets[:upto])                      # most negative signed return
    mfe = max(rets[:upto])
    term = rets[-1]
    cost = row.get("cost") or 0.0
    return {
        "status": "OK", "H": H, "entry_price": entry,
        "ret_pct": round(term, 4),
        "net_ret_pct": round(term - cost, 4),
        "hit": 1 if hit_bar else 0,
        "hit_bar": hit_bar,
        "mae_pct": round(mae, 4),
        "mfe_pct": round(mfe, 4),
        "ret_at_hit_pct": round(rets[hit_bar - 1], 4) if hit_bar else None,
        "net_at_hit_pct": round(rets[hit_bar - 1] - cost, 4) if hit_bar else None,
    }


# --------------------------------------------------------------------------
# reporting
# --------------------------------------------------------------------------
def cell(rows, label):
    """Summary of one slice. `rows` are OK-status, de-duplicated events."""
    if not rows:
        return {"label": label, "n": 0}
    d = {
        "label": label,
        "n": len(rows),
        "n_dates": len(set(r["entry_date"] for r in rows)),
        "n_symbols": len(set(r["symbol"] for r in rows)),
        "hit_rate": round(st.mean([r["hit"] for r in rows]), 4),
        "hit_rate_ci": boot_rate(rows, "hit"),
        "stamped_hit_rate_mean": round(st.mean([r["stamped_hit_rate"] for r in rows
                                                if r.get("stamped_hit_rate") is not None]), 4),
        "ret_pct": describe([r["ret_pct"] for r in rows]),
        "net_ret_pct": describe([r["net_ret_pct"] for r in rows]),
        "net_ret_ci": date_cluster_bootstrap(rows, "net_ret_pct"),
        "mae_pct": describe([r["mae_pct"] for r in rows]),
        "mfe_pct": describe([r["mfe_pct"] for r in rows]),
        "frac_net_positive": round(st.mean([1 if r["net_ret_pct"] > 0 else 0
                                            for r in rows]), 4),
    }
    mae = [r["mae_pct"] for r in rows]
    for thr in (-2, -3, -5, -10):
        d[f"frac_mae_worse_than_{abs(thr)}pct"] = round(
            sum(1 for v in mae if v <= thr) / len(mae), 4)
    hb = [r["hit_bar"] for r in rows if r["hit_bar"]]
    d["median_bars_to_hit"] = round(st.median(hb), 2) if hb else None
    return d


def calibration(rows):
    """Does realised net move track predicted net move?"""
    xs = [r["net_expected_move_pct"] for r in rows]
    ys = [r["net_ret_pct"] for r in rows]
    n = len(xs)
    if n < 10:
        return {"n": n}
    mx, my = st.mean(xs), st.mean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    syy = sum((y - my) ** 2 for y in ys)
    slope = sxy / sxx if sxx else None
    r = sxy / math.sqrt(sxx * syy) if sxx and syy else None
    # by predicted-move quintile
    order = sorted(range(n), key=lambda i: xs[i])
    q = []
    for b in range(5):
        lo, hi = b * n // 5, (b + 1) * n // 5
        ix = order[lo:hi]
        if not ix:
            continue
        q.append({"quintile": b + 1, "n": len(ix),
                  "pred_net_mean": round(st.mean([xs[i] for i in ix]), 3),
                  "realised_net_mean": round(st.mean([ys[i] for i in ix]), 3),
                  "realised_net_median": round(st.median([ys[i] for i in ix]), 3),
                  "hit_rate": round(st.mean([rows[i]["hit"] for i in ix]), 4)})
    return {"n": n,
            "pred_net_mean": round(mx, 4), "realised_net_mean": round(my, 4),
            "optimism_pp": round(mx - my, 4),
            "slope": round(slope, 4) if slope is not None else None,
            "pearson_r": round(r, 4) if r is not None else None,
            "r_squared": round(r * r, 4) if r is not None else None,
            "quintiles": q,
            "interpretation": "slope 1.0 = perfectly calibrated; slope ~0 = the "
                              "prediction carries no information about the realised "
                              "move; optimism_pp > 0 = prediction systematically high"}


def entry_contamination(rows):
    """Trigger-stamped `price` vs the panel price at the entry bar, in the
    direction of the trade. A stamped price that is extreme relative to the
    panel manufactures apparent reversion."""
    out = []
    for r in rows:
        rp, pp = r.get("rec_price"), r.get("panel_price")
        if not rp or not pp:
            continue
        sgn = 1.0 if r["side"] == "LONG" else -1.0
        # >0 means the stamped price was already FAVOURABLE vs panel, i.e. the
        # stamp sat further into the stretch than the panel close did
        out.append(-sgn * (rp - pp) / pp * 100)
    return {"note": "positive = the trigger-stamped price sat further into the "
                    "stretch than the panel close, so measuring from the stamp "
                    "manufactures reversion",
            **describe(out)}




# --------------------------------------------------------------------------
# supplementary controls (exploratory; declared in REPORT, not in the rule)
# --------------------------------------------------------------------------
def unconditional_baseline(sym, side, H, panel, trading):
    """Mean H-bar signed return for this symbol/side over EVERY admissible entry
    day in the panel. The 'what if I had entered on a random day' control that
    separates signal from market drift."""
    sgn = 1.0 if side == "LONG" else -1.0
    rets = []
    for i in range(0, len(trading) - H):
        a = panel[trading[i]].get(sym, {}).get("last_price")
        b = panel[trading[i + H]].get(sym, {}).get("last_price")
        if a and b:
            rets.append(sgn * (b - a) / a * 100)
    return st.mean(rets) if rets else None


def paired_diff_bootstrap(rows_a, rows_b, key, n=BOOT, seed=SEED, ci=CI):
    """Difference in means between two slices, resampling whole ET dates from
    the union so the two arms move together under the same market draws."""
    da, db = {}, {}
    for r in rows_a:
        if r.get(key) is not None:
            da.setdefault(r["entry_date"], []).append(r[key])
    for r in rows_b:
        if r.get(key) is not None:
            db.setdefault(r["entry_date"], []).append(r[key])
    dates = sorted(set(da) | set(db))
    if len(dates) < 3:
        return {"n_dates": len(dates), "point": None}
    fa = [v for d in da for v in da[d]]
    fb = [v for d in db for v in db[d]]
    if not fa or not fb:
        return {"point": None}
    point = st.mean(fa) - st.mean(fb)
    rng = random.Random(seed)
    draws = []
    for _ in range(n):
        va, vb = [], []
        for _ in range(len(dates)):
            d = dates[rng.randrange(len(dates))]
            va.extend(da.get(d, [])); vb.extend(db.get(d, []))
        if va and vb:
            draws.append(st.mean(va) - st.mean(vb))
    a = (1 - ci) / 2
    return {"n_a": len(fa), "n_b": len(fb), "n_dates": len(dates),
            "diff": round(point, 4), "lo": round(pct(draws, a), 4),
            "hi": round(pct(draws, 1 - a), 4), "ci": ci,
            "excludes_zero": (pct(draws, a) > 0) or (pct(draws, 1 - a) < 0)}



def replicate_screener_win(row, panel, trading, H):
    """The screener calls an event a WIN when z crosses back through zero within
    EVENT_TIMEOUT bars (brain/mean_reversion_screener.py:513) - against a mean
    that MOVES. The fixed entry-time `target` in the primary cell is a different,
    stricter test when the mean drifts toward the price. The panel carries both
    `z_now` and `target_price` per symbol per day, so the screener's own win
    definition can be replicated exactly rather than approximated.

    Returns (hit_z, hit_moving_target) as 0/1, or (None, None) if not evaluable.
    """
    i0 = row.get("entry_idx")
    if i0 is None or i0 + H > len(trading) - 1:
        return None, None
    sgn = 1.0 if row["side"] == "LONG" else -1.0
    hz = hm = 0
    for k in range(1, H + 1):
        pr = panel[trading[i0 + k]].get(row["symbol"])
        if not pr:
            return None, None
        z = pr.get("z_now")
        px, tgt = pr.get("last_price"), pr.get("target_price")
        if z is not None and ((row["side"] == "LONG" and z >= 0) or
                              (row["side"] == "SHORT" and z <= 0)):
            hz = 1
        if px and tgt and ((row["side"] == "LONG" and px >= tgt) or
                           (row["side"] == "SHORT" and px <= tgt)):
            hm = 1
        if hz and hm:
            break
    return hz, hm


def supplementary(dedup, ok_primary, panel, trading, recs):
    sup = {}

    # 1. horizon-matched hit rate. The stamped hit_rate uses EVENT_TIMEOUT=15
    #    bars; the primary cell uses round(expected_revert_bars) ~ 6-9. Rerun at
    #    a fixed 15 bars so the comparison is like-for-like.
    for H in (5, 10, 15):
        ok, disp = [], {}
        for e in dedup:
            e2 = dict(e); e2["fixedH"] = float(H)
            o = outcome(e2, panel, trading, "fixedH", "panel")
            disp[o["status"]] = disp.get(o["status"], 0) + 1
            if o["status"] == "OK":
                ok.append({**e2, **o})
        sup[f"fixed_horizon_{H}_bars"] = {
            "disposition": disp,
            "n": len(ok),
            "hit_rate": round(st.mean([r["hit"] for r in ok]), 4) if ok else None,
            "hit_rate_ci": boot_rate(ok, "hit") if ok else None,
            "net_ret_ci": date_cluster_bootstrap(ok, "net_ret_pct") if ok else None,
            "mae_median": round(st.median([r["mae_pct"] for r in ok]), 4) if ok else None,
            "stamped_hit_rate_mean": round(st.mean(
                [r["stamped_hit_rate"] for r in ok if r.get("stamped_hit_rate")]), 4) if ok else None,
        }

    # 2. regime census - the PREREG asserted a single-regime window; check it
    reg_all, reg_prim = {}, {}
    for r in recs:
        if r.get("to") != "TRIGGER":
            continue
        g = (r.get("regime") or {}).get("regime")
        reg_all[g] = reg_all.get(g, 0) + 1
    for r in ok_primary:
        reg_prim[r["regime"]] = reg_prim.get(r["regime"], 0) + 1
    sup["regime_census"] = {
        "to_TRIGGER_all_records": reg_all,
        "primary_cell_dedup_uncensored": reg_prim,
        "note": "PREREG's literal sentence - every SCREENER report is tagged "
                "RISK_ON - is TRUE (49/49). The inference drawn from it, that this "
                "is a single-regime sample, is NOT: the live screener loop tagged "
                "249 of 1,197 to-TRIGGER records STRESS and 2 RISK_OFF. The nightly "
                "EOD snapshot never saw those intraday episodes. Erratum in REPORT.",
    }

    # 3. censoring bias - which dates survive
    surv = sorted(set(r["entry_date"] for r in ok_primary))
    allentry = sorted(set(e["entry_date"] for e in dedup if e.get("entry_date")))
    sup["censoring"] = {
        "entry_dates_all": len(allentry),
        "entry_dates_surviving": len(surv),
        "surviving_first": surv[0] if surv else None,
        "surviving_last": surv[-1] if surv else None,
        "dropped_dates": [d for d in allentry if d not in set(surv)],
        "note": "a horizon of H bars needs H trading days of panel after entry, so "
                "the uncensored sample is systematically WEIGHTED TO THE EARLY WINDOW. "
                "Any drift specific to the late window is invisible here.",
    }

    # 4. drift control - realised vs the same symbol/side/horizon entered on a
    #    random day. Isolates signal from the window's market direction.
    diffs, base = [], []
    for r in ok_primary:
        b = unconditional_baseline(r["symbol"], r["side"], r["H"], panel, trading)
        if b is None:
            continue
        base.append(b)
        diffs.append(r["ret_pct"] - b)
    sup["drift_control"] = {
        "note": "baseline = mean H-bar signed return for the same symbol and side "
                "over every admissible entry day in the panel. excess = realised - "
                "baseline. If excess is ~0 the trigger adds nothing beyond being "
                "long/short that name in this window.",
        "baseline_mean_pct": round(st.mean(base), 4) if base else None,
        "realised_gross_mean_pct": round(st.mean([r["ret_pct"] for r in ok_primary]), 4),
        "excess_over_baseline": describe(diffs),
        "excess_ci": date_cluster_bootstrap(
            [{"entry_date": r["entry_date"], "x": d}
             for r, d in zip(ok_primary, diffs)], "x"),
    }
    for side in ("LONG", "SHORT"):
        sub = [(r, r["ret_pct"] - unconditional_baseline(r["symbol"], r["side"], r["H"], panel, trading))
               for r in ok_primary if r["side"] == side]
        sub = [(r, d) for r, d in sub if d is not None]
        if sub:
            sup["drift_control"][f"excess_{side}"] = date_cluster_bootstrap(
                [{"entry_date": r["entry_date"], "x": d} for r, d in sub], "x")

    # 4b. faithful replication of the screener's own win definition
    rep = []
    for r in ok_primary:
        hz, hm = replicate_screener_win(r, panel, trading, r["H"])
        if hz is not None:
            rep.append({"entry_date": r["entry_date"], "hz": hz, "hm": hm,
                        "hf": r["hit"], "stamped": r.get("stamped_hit_rate")})
    rep15 = []
    for r in dedup:
        if r.get("entry_idx") is None:
            continue
        hz, hm = replicate_screener_win(r, panel, trading, 15)
        if hz is not None:
            rep15.append({"entry_date": r["entry_date"], "hz": hz, "hm": hm})
    sup["screener_win_definition_replicated"] = {
        "note": "the screener's win = z crosses 0 within EVENT_TIMEOUT=15 bars "
                "against a MOVING mean (screener.py:513). The primary cell instead "
                "uses the fixed entry-time `target`, which is stricter when the mean "
                "drifts toward the price. Both are shown so the gap to the stamped "
                "hit_rate cannot be blamed on a definitional mismatch.",
        "at_record_horizon": {
            "n": len(rep),
            "hit_z_cross_zero": round(st.mean([r["hz"] for r in rep]), 4) if rep else None,
            "hit_z_ci": boot_rate(rep, "hz") if rep else None,
            "hit_moving_target": round(st.mean([r["hm"] for r in rep]), 4) if rep else None,
            "hit_fixed_target_primary": round(st.mean([r["hf"] for r in rep]), 4) if rep else None,
            "stamped_mean": round(st.mean([r["stamped"] for r in rep if r["stamped"]]), 4) if rep else None,
        },
        "at_screener_15_bars": {
            "n": len(rep15),
            "hit_z_cross_zero": round(st.mean([r["hz"] for r in rep15]), 4) if rep15 else None,
            "hit_z_ci": boot_rate(rep15, "hz") if rep15 else None,
            "hit_moving_target": round(st.mean([r["hm"] for r in rep15]), 4) if rep15 else None,
        },
    }

    # 4c. signal integrity by session. Tests the claim that off-hours triggers
    #     are frozen-tape artifacts. NOTE: analyze_symbol() only assigns
    #     STRETCHED/TRIGGER when abs(z_now) >= z_entry (=2.0), so "no records
    #     near z=0" is TRUE BY CONSTRUCTION and proves nothing on its own. What
    #     is informative is whether the off-hours |z| DISTRIBUTION matches the
    #     in-session one, and whether forward outcomes differ (they do not).
    zs = {}
    for r in recs:
        if r.get("to") != "TRIGGER" or r.get("z") is None:
            continue
        et = datetime.fromisoformat(r["ts"]).astimezone(ET)
        zs.setdefault(session_of(et), []).append(abs(r["z"]))
    sup["signal_integrity_by_session"] = {
        "note": "abs(z) at trigger. The z_entry=2.0 gate makes the lower bound "
                "structural; only the shape of the distribution is evidence.",
        "z_entry_gate": 2.0,
        "by_session": {k: {"n": len(v), "min": round(min(v), 2),
                           "median": round(st.median(v), 2),
                           "max": round(max(v), 2),
                           "n_below_gate": sum(1 for x in v if x < 2.0)}
                       for k, v in sorted(zs.items())},
        "frozen_tape_hypothesis": "FALSIFIED for off-hours: |z| spans 2.00-4.10, "
                                  "median 2.16, matching RTH (2.00-3.52, median "
                                  "2.10). No degenerate cluster of near-zero z.",
    }

    # 5. head-to-head differences the operator asked about
    def sl(f):
        return [r for r in ok_primary if f(r)]
    sup["contrasts"] = {
        "OPEN10_minus_RTHrest_net": paired_diff_bootstrap(
            sl(lambda r: r["session"] == "OPEN10"),
            sl(lambda r: r["session"] == "RTH_REST"), "net_ret_pct"),
        "OPEN10_minus_RTHrest_hit": paired_diff_bootstrap(
            sl(lambda r: r["session"] == "OPEN10"),
            sl(lambda r: r["session"] == "RTH_REST"), "hit"),
        "RTH_minus_OFFHOURS_net": paired_diff_bootstrap(
            sl(lambda r: r["rth"]), sl(lambda r: r["session"] == "OFF_HOURS"),
            "net_ret_pct"),
        "CSEST_minus_IBLIVE_net": paired_diff_bootstrap(
            sl(lambda r: r["spread_source"] == "CS_EST"),
            sl(lambda r: r["spread_source"] == "IB_LIVE"), "net_ret_pct"),
        "LONG_minus_SHORT_net": paired_diff_bootstrap(
            sl(lambda r: r["side"] == "LONG"),
            sl(lambda r: r["side"] == "SHORT"), "net_ret_pct"),
    }
    return sup


# --------------------------------------------------------------------------
def run():
    panel, gen, trading, all_days, files = load_panel()
    recs, bad = load_triggers()
    n_journal = sum(1 for l in open(JOURNAL, encoding="utf-8") if l.strip())

    qc = measurement_error(panel, all_days)
    events = build_events(recs, panel, gen, trading)

    # -------- de-duplication: one trigger per (symbol, ET date) ------------
    seen, dedup = set(), []
    for e in sorted(events, key=lambda x: x["ts"]):
        k = (e["symbol"], e["et_date"])
        if k in seen:
            continue
        seen.add(k)
        dedup.append(e)

    results = {
        "study": "S007-trigger-outcomes",
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "exploratory": True,
        "seed": SEED, "bootstrap_draws": BOOT,
        "emitter": {
            "trigger_log_written_by": "brain/mean_reversion_screener.py:956 "
                                      "(_append_jsonl(TRIGGER_FILE, ...))",
            "architecture": "bar-based: z/mean/std computed from numpy arrays of "
                            "DAILY closes; daily history refreshed every 6h "
                            "(line 901); live quotes polled on --interval, "
                            "default 300s, floored at 60s (lines 980, 994)",
            "not_written_by": "antigravity_scanner.py",
            "tick_buffer_in_path": False,
        },
        "bar_definition": {
            "bar": "one trading day",
            "evidence": "brain/mean_reversion_screener.py:318 barSizeSetting='1 day', "
                        "BAR_DURATION='2 Y', useRTH=True, whatToShow=ADJUSTED_LAST",
            "corroboration": "expected_revert_bars takes half-integer values "
                             "(np.median of integer bar counts)",
        },
        "coverage": {
            "screener_files": len(files),
            "panel_calendar_days": len(all_days),
            "panel_first": all_days[0], "panel_last": all_days[-1],
            "panel_trading_days": len(trading),
            "trading_first": trading[0], "trading_last": trading[-1],
            "symbols_in_panel": len(panel[trading[0]]),
            "trigger_records_total": len(recs),
            "trigger_unparseable": bad,
            "journal_records": n_journal,
            "to_TRIGGER_records": sum(1 for r in recs if r.get("to") == "TRIGGER"),
            "to_TRIGGER_symbols": len(set(r["symbol"] for r in recs
                                          if r.get("to") == "TRIGGER")),
            "dedup_symbol_date_pairs": len(dedup),
            "regimes_present": sorted(set(
                (r.get("regime") or {}).get("regime") for r in recs)),
            "school_tape_usable": False,
            "school_tape_reason":
                "School/tape/*.jsonl carries a VIX/VVIX/vx_front series only. Keys are "
                "{ts,t,vix,upper,lower,mean,z,regime,vvix,vx_front,bb_period,bb_std_mult,"
                "cooldown_sec,sig_z} (day) / {...,contango,in_window,has_position} "
                "(overnight). There is no symbol field and no equity price, so it cannot "
                "be joined to a 77-symbol equity trigger log at any frequency.",
        },
        "qc_measurement_error": qc,
    }

    # -------- session / dedup census -------------------------------------
    census = {}
    for lbl, pop in (("raw_records", events), ("dedup", dedup)):
        c = {}
        for e in pop:
            c[e["session"]] = c.get(e["session"], 0) + 1
        census[lbl] = {"n": len(pop), "by_session": c}
    results["census"] = census

    # -------- outcomes ----------------------------------------------------
    results["outcomes"] = {}
    for hk, hname in (("erb", "expected_revert_bars"), ("hlb", "half_life_bars")):
        for conv in ("panel", "record"):
            ok, stat_counts = [], {}
            for e in dedup:
                o = outcome(e, panel, trading, hk, conv)
                stat_counts[o["status"]] = stat_counts.get(o["status"], 0) + 1
                if o["status"] == "OK":
                    ok.append({**e, **o})
            key = f"H={hname}|entry={conv}"
            block = {"disposition": stat_counts, "all": cell(ok, "ALL")}

            if conv == "panel" and hk == "erb":
                block["entry_contamination"] = entry_contamination(ok)
                block["calibration"] = calibration(ok)
                block["splits"] = {
                    "a_rth_vs_outside": {
                        "RTH_0930_1600": cell([r for r in ok if r["rth"]], "RTH"),
                        "OUTSIDE_weekday": cell(
                            [r for r in ok if r["session"] == "OFF_HOURS"], "OFF_HOURS"),
                        "WEEKEND": cell(
                            [r for r in ok if r["session"] == "WEEKEND"], "WEEKEND"),
                    },
                    "b_open10_vs_rest": {
                        "OPEN_first10min": cell(
                            [r for r in ok if r["session"] == "OPEN10"], "OPEN10"),
                        "RTH_rest": cell(
                            [r for r in ok if r["session"] == "RTH_REST"], "RTH_REST"),
                    },
                    "c_spread_source": {
                        "CS_EST": cell([r for r in ok if r["spread_source"] == "CS_EST"],
                                       "CS_EST"),
                        "IB_LIVE": cell([r for r in ok if r["spread_source"] == "IB_LIVE"],
                                        "IB_LIVE"),
                    },
                    "d_side": {
                        "LONG": cell([r for r in ok if r["side"] == "LONG"], "LONG"),
                        "SHORT": cell([r for r in ok if r["side"] == "SHORT"], "SHORT"),
                    },
                }
                ok_primary = list(ok)
                # ---- pre-registered adjudication (primary cell only) -----
                m = block["all"]["net_ret_ci"]
                if len(ok) < MIN_N_FOR_VERDICT:
                    v, why = "INCONCLUSIVE", (
                        f"{len(ok)} de-duplicated uncensored triggers < "
                        f"{MIN_N_FOR_VERDICT} required by PREREG")
                elif m["point"] is not None and m["point"] < KILL_THRESHOLD and m["hi"] < 0:
                    v, why = "KILL", (f"mean net {m['point']}pp < {KILL_THRESHOLD}pp and "
                                      f"90% CI [{m['lo']}, {m['hi']}] entirely below zero")
                elif m["point"] is not None and m["point"] > 0 and m["lo"] > 0:
                    v, why = "PASS", (f"mean net {m['point']}pp > 0 and 90% CI "
                                      f"[{m['lo']}, {m['hi']}] excludes zero")
                else:
                    v, why = "FAIL", (f"mean net {m['point']}pp, 90% CI "
                                      f"[{m['lo']}, {m['hi']}] contains zero "
                                      f"or point is not > 0")
                results["verdict"] = {"verdict": v, "reason": why,
                                      "rule": "PREREG.md, 'Pre-registered rule'",
                                      "primary_cell": key,
                                      "n_dedup_uncensored": len(ok)}
            results["outcomes"][key] = block

    # raw (non-deduplicated) comparison, labelled, no intervals
    ok_raw = []
    for e in events:
        o = outcome(e, panel, trading, "erb", "panel")
        if o["status"] == "OK":
            ok_raw.append({**e, **o})
    results["raw_records_uncorrected"] = {
        "warning": "per-record, NOT independent; 1 (symbol,date) pair fired up to 22 "
                   "times. Shown only to demonstrate that de-duplication does not "
                   "change the picture. No interval is quoted on this cell.",
        "n": len(ok_raw),
        "hit_rate": round(st.mean([r["hit"] for r in ok_raw]), 4) if ok_raw else None,
        "net_ret_mean": round(st.mean([r["net_ret_pct"] for r in ok_raw]), 4) if ok_raw else None,
        "mae_median": round(st.median([r["mae_pct"] for r in ok_raw]), 4) if ok_raw else None,
    }

    results["supplementary"] = supplementary(dedup, ok_primary, panel, trading, recs)

    # -------- provenance of the stamped hit_rate -------------------------
    results["stamped_hit_rate_provenance"] = {
        "computed_in": "brain/mean_reversion_screener.py:583",
        "expression": "s.hit_rate = round(len(wins) / len(events), 3)",
        "events_from": "extract_events(), brain/mean_reversion_screener.py:495-527",
        "win_definition": "z crosses back through 0 within EVENT_TIMEOUT=15 daily bars "
                          "(line 513); no stop, no adverse-excursion limit",
        "data": "2 years of the symbol's own daily ADJUSTED_LAST bars, refetched each run",
        "circular_wrt_journal": False,
        "why_it_is_still_optimistic":
            "It is a backtest statistic, not a journal statistic, so it is not circular "
            "with mean_reversion_triggers.jsonl. But extract_events() has no loss state "
            "either: an event that runs to z=-6 and touches the mean on bar 14 is a WIN "
            "with no penalty, and its exit price is taken AT the touch. The stamped "
            "hit_rate is therefore P(touch the mean within 15 bars | infinite risk "
            "tolerance) - the same blindness as the live state machine, relocated into "
            "the backtest.",
        "per_symbol_not_global": True,
        "distinct_values_in_log": len(set(r.get("hit_rate") for r in recs
                                          if r.get("to") == "TRIGGER")),
    }

    # -------- manifest ----------------------------------------------------
    inputs = []
    for p in (TRIGGERS, JOURNAL, HERE / "analyze.py",
              ROOT / "brain" / "mean_reversion_screener.py"):
        if p.exists():
            inputs.append({"path": str(p.relative_to(ROOT)), "bytes": p.stat().st_size,
                           "sha256": sha256(p)})
    manifest = {
        "study": "S007-trigger-outcomes",
        "repo_root": str(ROOT),
        "generated_utc": results["generated_utc"],
        "inputs": inputs,
        "screener_panel": {
            "glob": SCREENER_GLOB, "file_count": len(files),
            "date_range": [all_days[0], all_days[-1]],
            "trading_days": len(trading),
            "files": [{"name": f.name, "sha256": sha256(f)} for f in files],
        },
    }
    (HERE / "data_manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8")
    results.pop("_primary_rows", None)
    (HERE / "results.json").write_text(
        json.dumps(results, indent=2), encoding="utf-8")
    return results


# --------------------------------------------------------------------------
def self_test():
    """Unit-test the outcome maths on a synthetic panel. No repo I/O."""
    trading = [f"2026-07-{d:02d}" for d in range(13, 25)]
    P = {d: {} for d in trading}
    # SHORT from 100, target 90: dips to 97, spikes to 106 (adverse), then 89.
    px = [100, 97, 106, 103, 89, 88]
    for i, d in enumerate(trading[:len(px)]):
        P[d]["AAA"] = {"last_price": px[i]}
    for d in trading[len(px):]:
        P[d]["AAA"] = {"last_price": 88}
    row = {"symbol": "AAA", "side": "SHORT", "target": 90.0, "cost": 1.0,
           "entry_idx": 0, "panel_price": 100.0, "rec_price": 100.0, "erb": 4.0}
    o = outcome(row, P, trading, "erb", "panel")
    assert o["status"] == "OK", o
    assert o["H"] == 4
    assert o["hit"] == 1 and o["hit_bar"] == 4, o
    assert abs(o["ret_pct"] - 11.0) < 1e-9, o          # short 100 -> 89
    assert abs(o["net_ret_pct"] - 10.0) < 1e-9, o
    assert abs(o["mae_pct"] - (-6.0)) < 1e-9, o        # spike to 106
    assert abs(o["mfe_pct"] - 11.0) < 1e-9, o
    print("  outcome(): SHORT hit-with-adverse-excursion  OK")

    # LONG that never reaches target -> hit 0, MAE over the full horizon
    px2 = [100, 96, 94, 97, 99]
    for i, d in enumerate(trading[:len(px2)]):
        P[d]["BBB"] = {"last_price": px2[i]}
    for d in trading[len(px2):]:
        P[d]["BBB"] = {"last_price": 99}
    row2 = {"symbol": "BBB", "side": "LONG", "target": 110.0, "cost": 0.5,
            "entry_idx": 0, "panel_price": 100.0, "rec_price": 100.0, "erb": 4.0}
    o2 = outcome(row2, P, trading, "erb", "panel")
    assert o2["hit"] == 0 and o2["hit_bar"] is None, o2
    assert abs(o2["mae_pct"] - (-6.0)) < 1e-9, o2
    assert abs(o2["ret_pct"] - (-1.0)) < 1e-9, o2
    assert abs(o2["net_ret_pct"] - (-1.5)) < 1e-9, o2
    print("  outcome(): LONG no-hit, MAE over full horizon  OK")

    # censoring
    row3 = dict(row); row3["entry_idx"] = len(trading) - 2; row3["erb"] = 9.0
    assert outcome(row3, P, trading, "erb", "panel")["status"] == "CENSORED"
    print("  outcome(): censoring at panel end  OK")

    # session classification
    for h, m, wd_, exp in ((9, 35, 2, "OPEN10"), (9, 45, 2, "RTH_REST"),
                           (15, 59, 2, "RTH_REST"), (16, 1, 2, "OFF_HOURS"),
                           (3, 0, 2, "OFF_HOURS"), (11, 0, 5, "WEEKEND")):
        d = datetime(2026, 7, 13 + (wd_ - 0), h, m)     # 2026-07-13 is a Monday
        assert session_of(d) == exp, (h, m, wd_, session_of(d), exp)
    print("  session_of(): boundaries 09:30 / 09:40 / 16:00 / weekend  OK")

    # bootstrap determinism + sanity
    rows = [{"entry_date": f"d{i%7}", "v": float(i % 5)} for i in range(200)]
    b1 = date_cluster_bootstrap(rows, "v", seed=1, n=500)
    b2 = date_cluster_bootstrap(rows, "v", seed=1, n=500)
    assert b1 == b2 and b1["lo"] <= b1["point"] <= b1["hi"], (b1, b2)
    print("  date_cluster_bootstrap(): deterministic, interval brackets point  OK")
    print("\nself-test: ALL PASS")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true")
    a = ap.parse_args()
    if a.self_test:
        self_test()
        sys.exit(0)
    res = run()
    print(json.dumps(res.get("verdict", {}), indent=2))
    print("\nwrote:", HERE / "results.json")
