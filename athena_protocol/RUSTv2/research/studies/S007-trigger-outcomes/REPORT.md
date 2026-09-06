# S007 — Realised forward outcomes of `to: TRIGGER` events

# FAIL

Pre-registered rule (`PREREG.md`): *PASS if the mean net realised return at
H = round(expected_revert_bars), over de-duplicated triggers with a complete
uncensored horizon, panel entry, is > 0 and the 90% date-clustered bootstrap
interval excludes zero.*

Mean net realised return **−0.32 pp**, 90% CI **[−1.11, +0.37]**, n = 325.
The interval contains zero. **FAIL**, not KILL — the point estimate is well
above the −0.5 pp kill threshold and the interval is two-sided.

**Exploratory throughout.** This study measures what happened. It adjudicates
no promotion gate.

---

## 1. Coverage, and what could not be measured

### What writes the trigger log

`mean_reversion_triggers.jsonl` is appended by
**`brain/mean_reversion_screener.py:956`**. It is a **bar-based** screener:
`z`, `mean` and `std` come from numpy arrays of **daily** closes; the daily
history is refreshed **every 6 hours** (line 901); live quotes are polled on
`--interval`, default 300 s with a 60 s floor (lines 980, 994). It is **not**
written by `antigravity_scanner.py`, and **there is no tick buffer in this
path** — nothing in this study is attributed to tick- or buffer-level
behaviour.

### `School/tape/` is unusable for this question — full stop

The brief assumed `School/tape/*.jsonl` was a per-symbol price tape. It is not.
Every record in all 64 files carries exactly these keys:

```
day:       ts, t, vix, upper, lower, mean, z, regime, vvix, vx_front,
           bb_period, bb_std_mult, cooldown_sec, sig_z
overnight: ts, t, vix, upper, lower, mean, z, regime, vx_front, contango,
           bb_period, bb_std_mult, in_window, has_position
```

**There is no symbol field and no equity price.** It is a VIX / VVIX / VX-front
tape written by the VIX brain, sampled every ~30 s. It cannot be joined to a
77-symbol equity trigger log at any frequency. `athena_protocol/data/backtest_data/`
was checked as the fallback and holds only SPX / VIX / VIX3M / VVIX parquet;
`backtest_results/` (both copies) is empty. No equity price file exists anywhere
under `athena_protocol/`.

### The price source actually used

`RUSTv2/reports/SCREENER/*/*/*_SCREENER.json` — 49 archived daily screener
reports, **2026-07-13 → 2026-08-30**, each carrying all **77** symbols with
`last_price`, `target_price`, `z_now`, `dollar_vol_20d`. No missing symbol, no
missing price, no gap. Dropping the 14 weekend-dated files leaves **35 trading
days, 2026-07-13 → 2026-08-28**.

This panel is a genuine cross-section: it records all 77 symbols every day
regardless of trigger state, so it does not inherit the trigger log's selection.

### Overlap with the trigger log — the honest number

| | |
|---|---|
| Trigger records total | 3,829 (0 unparseable) |
| `to: TRIGGER` records | **1,197** across 76 symbols, 43 ET dates |
| Unique (symbol, ET-date) pairs | **367** — one pair fired **22** times |
| Joined, de-duplicated, **uncensored** | **325** |
| Censored (horizon runs past 2026-08-28) | 38 |
| Trigger after panel ends | 4 |

The trigger log runs to 2026-08-31; the panel ends 2026-08-28. **1,197 raw
records is not the sample size.** Same-symbol re-triggering within a day is
extreme, and raw records are not independent observations. Everything below uses
the 325 de-duplicated uncensored triggers, across **29 entry dates and 75
symbols**, with intervals from a 10,000-draw bootstrap that resamples **whole ET
dates** (seed 20260831).

**The uncensored sample is weighted to the early window.** Surviving entry dates
run 2026-07-13 → 2026-08-21; five later dates (08-14, 08-24 … 08-28) drop out
entirely. Nothing here speaks to the last week of the log.

### What a "bar" is — inferred and stated

**One trading day.** `brain/mean_reversion_screener.py:318` requests
`barSizeSetting="1 day"` over `BAR_DURATION = "2 Y"`, `useRTH=True`,
`whatToShow=ADJUSTED_LAST`. So `expected_revert_bars` (median 7, range 4–12) and
`half_life_bars` are in **trading days**, not intraday bars. Corroborating:
`expected_revert_bars` takes half-integer values — what `np.median` of integer
bar counts produces.

### The panel's price field is measurably noisy — quantified two ways

`last_price` is a live IB quote (`mktDataType=3`, delayed) captured post-close,
not a settled close. Two independent estimates:

1. **Weekend experiment.** US equities do not trade Sat or Sun, so the true
   Sat→Sun change is exactly zero. Observed: N = 539, **sd 1.66 %**, median
   |Δ| 0.36 %, **27.8 % of observations move more than 1 %**, tail to ±17 %.
   Per-observation **sd ≈ 1.17 %**.
2. **The m20 identity.** `target_price` is the 20-day mean of daily-bar closes,
   so `20·(m20_t − m20_{t−1}) = close_t − close_{t−20}` holds exactly. Residual
   against the panel: N = 1,155, sd 1.35 % → per-observation **sd ≈ 0.96 %**.

Both land at **≈ 1 % per price observation.** Meanwhile `target_price` is
byte-identical **1078/1078** across every weekend, and `dollar_vol_20d` likewise.

> **The daily-bar cache is sound. The live quote is the defective field.**

That matters twice: the same field is what the state machine computes `z_now`
from, and what every trigger record stamps as `price`.

**Consequences, declared not discovered.** Terminal return over a ~7-bar horizon
is well conditioned — noise variance ≈ 2·(1.1 %)² ≈ 2.4 %% against a true 7-day
variance ≈ 31 %%, under 10 % of the total, so means are near-unbiased. But
**hit rate and MAE are max/min statistics over the path and are biased *upward*
by noise.** Cutting the other way, the panel is **closes-only**: intraday
touches and intraday excursions are invisible, which biases hit rate and MAE
*downward*. Neither is corrected. Both are declared.

### Could not be measured at all

Intraday path, fills, intrabar stops; any horizon under one trading day;
triggers after 2026-08-28; whether any trade was executable at the stamped price.

---

## 2. Where the stamped `hit_rate` comes from — and the real finding

Traced read-only to `brain/mean_reversion_screener.py:583`:

```
s.hit_rate = round(len(wins) / len(events), 3)
```

over events from `extract_events()` (lines 495–527), run on **2 years of the
symbol's own daily ADJUSTED_LAST bars**, refetched each run.

**It is not circular with the journal.** It is a backtest statistic computed
from price history, not from `mean_reversion_triggers.jsonl`. It is also
per-symbol, not global — 54 distinct values in the log; 0.467 is AIT's, not a
system-wide figure. The mean across the primary cell is 0.638.

**And it is not wrong.** This is the study's central result, and it is not the
one the brief anticipated. Replicating the screener's own win definition exactly
— *z crosses back through zero within `EVENT_TIMEOUT = 15` bars against a
moving mean* (line 513) — using the panel's own `z_now` field:

| Measure | Value | 90 % CI |
|---|---|---|
| **Screener's own definition, 15 bars** | **63.6 %** | [57.5, 69.6] |
| **Stamped `hit_rate`, mean over the same triggers** | **63.8 %** | — |

The stamped number reproduces to within 0.2 pp. **The estimate is honest. The
metric is not tradeable.** Three properties make it so:

1. **The target moves.** "z crosses zero" is satisfied when the 20-day mean
   rises to meet a stalled price, not only when the price falls to the mean. A
   short that merely stops going up scores a win at zero P&L.
2. **The horizon is 15 bars**, while the record's own `expected_revert_bars`
   is ~7.
3. **There is no loss state** — `extract_events()` has no stop, and takes the
   exit price *at* the touch. An event that runs to z = −6 and touches on bar 14
   is a win, unpenalised. The blindness the live state machine has is not absent
   from the backtest; it is the same blindness relocated.

Decomposing 63.8 % → the tradeable number, on the same 325 triggers:

| Definition | Hit rate | 90 % CI |
|---|---|---|
| z-cross-zero, moving mean, 15 bars *(stamped)* | 63.6 % | [57.5, 69.6] |
| z-cross-zero, moving mean, **record's own ~7-bar horizon** | 31.1 % | [26.0, 36.2] |
| **Price actually reaches the entry-time `target` within that horizon** | **21.5 %** | **[15.6, 27.3]** |

Roughly half the headline is the 15-vs-7 bar horizon; most of the rest is the
difference between the mean drifting to meet the price and the price actually
travelling to the target you were promised.

---

## 3. The economics

| | n | mean net | median net |
|---|---|---|---|
| **Target hit** | 70 (21.5 %) | **+6.86 pp** | +5.42 pp |
| **Not hit, exited at horizon** | 255 (78.5 %) | **−2.36 pp** | −1.39 pp |
| **All** | 325 | **−0.32 pp** | −0.79 pp |

98.6 % of hits are net-positive, so the win side is clean. The arithmetic:

> **Break-even hit rate = 2.36 / (6.86 + 2.36) = 25.6 %.
> Realised = 21.5 %, CI [15.6, 27.3].**

Break-even sits *inside* the confidence interval. The correct statement is
**indistinguishable from break-even, point estimate slightly below it** — not
"this loses money."

Costs are not the problem: `cost_round_trip_pct` median 0.45 %, mean 0.75 %.
42.2 % of triggers are net-positive at the horizon.

### Maximum adverse excursion — the number the state machine cannot see

Signed, close-basis, measured to the target-hit bar or the horizon:

| | |
|---|---|
| Mean | **−2.60 %** |
| Median | **−1.86 %** |
| p25 / p75 | −4.52 % / −0.04 % |
| p05 / p95 | −10.22 % / +4.42 % |
| Worst | **−26.20 %** |

| Goes against by more than | share |
|---|---|
| 2 % | **48.0 %** |
| 3 % | **38.5 %** |
| 5 % | **23.7 %** |
| 10 % | **5.5 %** |

**Nearly half of all triggers go more than 2 % against the position, and
one in four goes more than 5 % against, before either reaching target or timing
out.** None of this is visible in the transition log, because a position at
z = −2.6 that runs to z = −4.0 stays in TRIGGER and emits nothing. 78.5 % of
triggers never revert to target within their own predicted horizon at all.

Both stated biases apply: measurement noise inflates these, closes-only
deflates them relative to true intraday excursion.

---

## 4. The splits (exploratory — no split carries a PASS/FAIL)

All at H = round(expected_revert_bars), panel entry, de-duplicated, uncensored.
Contrasts are paired date-clustered bootstraps over the union of dates.

| Split | n | hit rate | net mean [90 % CI] | MAE med | MAE < −5 % |
|---|---|---|---|---|---|
| **RTH 09:30–16:00** | 207 | 19.3 % | −0.57 [−1.27, +0.13] | −2.04 | 24.6 % |
| **Outside, weekday** | 104 | 25.0 % | +0.19 [−1.39, +1.66] | −1.71 | 24.0 % |
| **Weekend-dated** | 14 | 28.6 % | −0.49 [−3.59, +1.84] | −0.95 | 7.1 % |
| **First 10 min (09:30–09:39)** | 42 | **9.5 %** | **−1.59** [−3.25, +0.14] | −2.26 | 16.7 % |
| **Rest of RTH** | 165 | 21.8 % | −0.31 [−1.01, +0.33] | −1.91 | 26.7 % |
| **CS_EST** (estimated spread) | 66 | 25.8 % | −0.81 [−2.11, +0.43] | −1.92 | 22.7 % |
| **IB_LIVE** (measured) | 259 | 20.5 % | −0.20 [−1.12, +0.63] | −1.85 | 23.9 % |
| **LONG** | 93 | 30.1 % | +2.36 [−0.20, +4.57] | −1.65 | 17.2 % |
| **SHORT** | 232 | 18.1 % | **−1.40 [−2.01, −0.81]** | −1.97 | 26.3 % |

| Contrast | difference | 90 % CI | excludes 0 |
|---|---|---|---|
| Open-10 − rest-of-RTH, **hit rate** | **−12.3 pp** | [−19.9, −3.8] | **yes** |
| Open-10 − rest-of-RTH, net return | −1.28 pp | [−3.02, +0.40] | no |
| RTH − off-hours, net return | −0.76 pp | [−2.17, +0.80] | no |
| CS_EST − IB_LIVE, net return | −0.61 pp | [−2.15, +0.95] | no |
| LONG − SHORT, net return | **+3.76 pp** | [+0.92, +6.20] | **yes** |

**(a) RTH vs outside — no detectable difference, and this is a real answer, not
a null result to be explained away.** The 90 % interval on the difference
(−0.76 pp [−2.17, +0.80]) spans zero, and off-hours triggers are if anything
marginally *better* on both hit rate (25.0 % vs 19.3 %) and net return
(+0.19 vs −0.57). **Off-hours triggers are not measurably worse than in-session
ones.**

The prior hypothesis that off-hours triggers were frozen-tape artifacts is
falsified independently of outcomes, and I verified it directly rather than
taking it on report. Every one of the 1,197 `to: TRIGGER` records carries
`|z|` ≥ 2.00, and the off-hours records span **2.00–4.10, median 2.16**,
against RTH's 2.00–3.52, median 2.10. The distributions are near-identical, with no
inflation of extreme values off-hours.

One caveat on how much that check proves, stated because it is easy to
over-read: `analyze_symbol()` only assigns STRETCHED/TRIGGER when
`abs(z_now) >= z_entry` (=2.0), so **"no records near z ≈ 0" is guaranteed by
construction, not an empirical finding.** What is genuinely informative is that
the off-hours |z| *distribution matches* the in-session one, and — the actual
evidence — that forward outcomes do not differ.

Note also what this split does and does not test. Entry is taken at the next
real post-close panel snapshot either way, so a bad quote at firing time does
not propagate into the outcome measurement. This tests whether the off-hours
*signal* has forward value. It does not test whether the price stamped in an
off-hours record was accurate.

**(b) The open is worse, not better — and this is the one split that resolves.**
Triggers in the first 10 minutes hit target **9.5 %** of the time against
**21.8 %** for the rest of the session; the difference of −12.3 pp has a 90 %
interval **[−19.9, −3.8] excluding zero**. The net-return difference (−1.28 pp)
does *not* separate from zero, so the effect is established on hit rate only.

> This is evidence **against** "the open genuinely mean-reverts harder." It is
> not evidence for any particular defect, and no mechanism is established here.

On mechanism, only what the code supports. `mean_reversion_triggers.jsonl` is
written by `brain/mean_reversion_screener.py:956`, a **bar-based** screener: it
computes `z`, `mean` and `std` from numpy arrays of **daily** closes, refreshes
that daily history **every 6 hours** (line 901), and polls live quotes on a
`--interval` defaulting to 300 s with a 60 s floor (lines 980, 994). **There is
no tick buffer anywhere in this path**, and nothing in this study should be
attributed to one.

Candidate explanations for the open effect, none tested and none preferred:

- **Opening price discovery.** `z_now` uses a live quote against a 20-day mean
  of closes through *yesterday* — which is the correct construction for a
  daily-bar signal, not a defect. But a first-10-minute print is a poor estimate
  of where the name settles, so a z built on it is noisier than the same z at
  11:00.
- **Opening spreads.** `pick_spread()` accepts any live spread up to
  `MAX_LIVE_SPREAD_PCT = 5.0 %`, so a wide opening book yields an
  unrepresentative `cost_round_trip_pct`.
- **Quote noise concentrated at the open.** §1 establishes ~1 % per-observation
  noise in the quote field; if that noise is larger at the open it would
  manufacture spurious z-extremes. **Untestable here** — the panel is post-close
  only, so it cannot resolve intraday noise structure.

**n = 42 over 20 dates.** The hit-rate difference resolves; the cause does not.

**(c) CS_EST vs measured — no detectable difference**, on 66 vs 259. The
estimated-spread path is not visibly producing worse signals.

**(d) Side** was not requested but dominates everything else. The short leg is
the only cell whose net return separates from zero, and it is negative:
**−1.40 pp [−2.01, −0.81]** on 232 triggers. Read section 5 before drawing a
conclusion from it.

---

## 5. Is `net_expected_move_pct` calibrated? No.

| | |
|---|---|
| Mean predicted net move | **+6.82 pp** |
| Mean realised net move | **−0.32 pp** |
| **Optimism** | **+7.15 pp** |
| Regression slope (realised on predicted) | **0.44** |
| Pearson r / R² | 0.274 / **0.075** |

By predicted-move quintile:

| Quintile | n | predicted net | realised net (mean) | realised net (median) | hit rate |
|---|---|---|---|---|---|
| 1 | 65 | +2.02 | −0.43 | −0.98 | **32.3 %** |
| 2 | 65 | +3.91 | −2.11 | −0.95 | 13.8 % |
| 3 | 65 | +5.74 | −0.17 | −0.66 | 32.3 % |
| 4 | 65 | +7.89 | −1.96 | −1.17 | 15.4 % |
| 5 | 65 | **+14.56** | **+3.06** | −0.22 | 13.8 % |

The prediction is optimistic by ~7 pp and explains **7.5 %** of the variance in
realised outcome. Realised return is **non-monotonic** across quintiles. Worse,
**hit rate falls as predicted move rises** — 32.3 % in Q1 against 13.8 % in Q5 —
which is mechanical: a larger predicted move means a more distant target, and a
more distant target is harder to reach in the same number of bars. As a ranking
key for *which trigger to take*, `net_expected_move_pct` is anti-predictive of
the thing it is used to promise.

Quintile 5's positive mean (+3.06) against a negative median (−0.22) is one or
two large winners, not a broad effect.

---

## 6. Does the signal contain anything real? Yes — and it is not enough.

The one control that separates signal from window: for every trigger, the mean
H-bar signed return for **the same symbol, same side, same horizon, entered on
every admissible day in the panel**.

| | |
|---|---|
| Random-entry baseline | **−2.54 %** |
| Realised gross | **+0.43 %** |
| **Excess over baseline** | **+2.97 pp**, 90 % CI **[+2.30, +3.60]** |
| Excess, LONG only | +4.74 [+2.32, +6.85] |
| Excess, SHORT only | +2.27 [+1.79, +2.83] |

**The timing carries genuine information.** Entering at a z-extreme beat
entering at a random point in the same name, on the same side, over the same
horizon, by ~3 pp gross — and the interval excludes zero for both legs
separately.

The baseline of −2.54 % is the other half of the story, and it is not market
drift: the equal-weighted panel returned only **+0.91 %** per 7 bars. It is
**symbol selection**. The names the screener shorts repeatedly are the names
that trended up hardest — HAE rose **+35 %** across the window and its 7-bar
SHORT baseline is **−8.66 %**; EXPO +12.5 %. 71 % of triggers are SHORT.

> The signal picks entry timing well and picks direction badly. A ~3 pp gross
> timing edge is consumed by shorting names that kept going up, plus ~0.75 pp of
> round-trip cost, leaving −0.32 pp.

Caveat, stated plainly: "entering at an extreme beats entering at random" is a
weak bar for a mean-reversion signal — it is close to true by construction for
any series with any short-horizon reversion. The excess establishes that the
extremes are real rather than measurement noise. It does not establish a
tradeable edge.

---

## 7. Threats to validity

1. **Measurement error in the price field** (~1 %/observation, §1). Inflates
   hit rate and MAE; the closes-only limitation deflates both. Uncorrected.
2. **Closes only.** No intraday high/low. True intraday MAE is deeper than
   anything reported; intraday target touches that reversed are invisible.
3. **Entry-price contamination is real but small.** The trigger-stamped `price`
   sits on average **+0.31 pp further into the stretch** than the panel close
   (median +0.22, p95 +3.97, range −10.7 to +11.1). Measuring from the stamp
   instead of the panel moves the headline from **−0.32 pp to −0.00 pp** —
   exactly the contamination size. This is why `panel` is the primary
   convention: a corrupt entry price manufactures reversion that was never
   available. **Anyone measuring this system from its own stamped prices will
   find ~0.3 pp of edge that does not exist.**
4. **35 trading days, 29 effective dates.** The date-clustered bootstrap treats
   29 dates as the resampling unit; that is the real resolution, not 325. This
   sample can detect effects of ~1 pp and cannot detect effects of ~0.3 pp.
5. **Censoring is not random** — it removes the last week (§1). Any late-window
   regime shift is invisible.
6. **Erratum on PREREG §"Population".** The sentence "Every SCREENER report in
   it is tagged RISK_ON" is true (49/49). The inference drawn from it — that
   this is a single-regime sample — is **not**: the live loop tagged **249 of
   1,197** `to: TRIGGER` records **STRESS** and 2 RISK_OFF (58 STRESS survive
   into the primary cell). The nightly EOD snapshot never saw those intraday
   episodes. The window is *predominantly* RISK_ON, not exclusively.
7. **The SHORT result is confounded with the window.** A 7-week rising tape
   punishes shorts. −1.40 pp on the short leg is not evidence that shorting
   stretched names is structurally unprofitable; it is evidence that it was
   unprofitable *here*.
8. **The open split rests on n = 42 over 20 dates.** The hit-rate difference
   resolves; the mechanism does not.
9. **Selection.** Per Rule 3 the cumulative ledger stands at ~106,101 evaluated
   plus 6 committed. This study evaluated **1** configuration and searched no
   parameter, but it reads a tape that has been searched many times before.

---

## 8. What this does and does not license

**Licensed:**
- The stamped `hit_rate` may not be quoted as a probability of reaching the
  stamped `target` within the stamped `expected_revert_bars`. On this sample
  that number is **21.5 % [15.6, 27.3]**, against 63.8 % stamped. The stamped
  figure is an accurate estimate of a different, untradeable quantity.
- `net_expected_move_pct` may not be quoted as an expected return, and should
  not be used as a ranking key: optimistic by ~7 pp, R² 0.075, anti-correlated
  with hit rate.
- A loss state, or an explicit stop, is warranted on the evidence: 48 % of
  triggers breach −2 %, 23.7 % breach −5 %.
- Any future measurement of this system must use an independent price panel,
  not the trigger log's own `price` field (threat 3).
- **Off-hours triggers need not be suppressed on the evidence available.** They
  are not measurably worse than in-session triggers on hit rate, net return or
  MAE, and their |z| distribution matches. Suppressing them would remove 104 of
  325 observations for no measured benefit. (This licenses *not acting*; it is
  not a positive finding that they are good.)
- **The first 10 minutes is the one session slice with a resolved negative
  finding** (−12.3 pp hit rate, CI excluding zero). Gating it is defensible on
  hit rate; the net-return case for gating it is not established.

**Not licensed:**
- **No claim that the signal has no edge.** It has a measurable +2.97 pp gross
  timing edge over matched random entry. It fails to survive direction and cost.
- **No claim that it loses money.** Net is −0.32 pp with an interval spanning
  zero, and break-even hit rate sits inside the hit-rate interval.
- **No claim about the short leg structurally**, or about any regime other than
  the predominantly-RISK_ON window sampled.
- **No mechanism for the open effect.** The open under-performs on hit rate;
  the cause is unresolved, and nothing here may be attributed to tick- or
  buffer-level behaviour — the emitting path is bar-based with a ≥60 s poll.
- **No claim that off-hours triggers are defective.** They are not measurably
  worse, and their |z| distribution matches the in-session one.
- **Nothing about intraday behaviour, execution, or options.**

**The one number to carry forward:** on 325 de-duplicated triggers over 29
trading dates, this signal reaches its own stated target within its own stated
horizon **21.5 %** of the time and needs **25.6 %** to break even.

---

## 9. Reproduction

```
cd research/studies/S007-trigger-outcomes
python3 analyze.py --self-test     # 5 unit tests on the outcome maths
python3 analyze.py                 # ~26 s, rewrites results.json + data_manifest.json
```

Read-only outside this directory. Seed 20260831, 10,000 bootstrap draws,
deterministic. Inputs hashed in `data_manifest.json` (trigger log, journal,
`brain/mean_reversion_screener.py`, `analyze.py`, and all 49 panel files).
Per-trigger audit trail in `trigger_outcomes.csv` (325 rows).
