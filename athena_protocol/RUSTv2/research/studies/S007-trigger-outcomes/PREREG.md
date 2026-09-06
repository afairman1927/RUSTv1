# S007 — Realised forward outcomes of `to: TRIGGER` events

**Status: EXPLORATORY THROUGHOUT** (PROTOCOL.md Rule 1, third paragraph).
This study measures what already happened. It does not adjudicate a promotion
gate. The one confirmatory rule below governs a *forward* claim only, and is
declared before any outcome number was computed.

**Written:** 2026-08-31, after stages 1-2 (Ingest, Qualify) and before any
outcome statistic was calculated. Sequencing is stated explicitly in the
"What had been seen" section so a reader can audit the claim.

---

## Question

`mean_reversion_screener.py` emits a state-machine transition log. The machine
has states NEUTRAL / STRETCHED / TRIGGER and **no loss state**: a position that
runs further against itself stays in TRIGGER and emits nothing. Every recorded
*exit* from TRIGGER is therefore toward the mean, and any statistic derived
from transitions alone is survivorship-biased upward.

Going around that: reconstruct each `to: TRIGGER` event's forward price path
from an independent daily price panel, and compute what actually happened —
including the adverse excursions the machine cannot see.

---

## What had been seen when this was written

Declared so the pre-registration can be audited rather than trusted.

**Seen (stages 1-2, data provenance and hygiene):**
- `School/tape/` schema and full key inventory — established it is a VIX/VVIX
  tape with no symbol field, unusable for a 77-symbol equity join.
- `reports/SCREENER/*/*/*_SCREENER.json` — 49 files, 2026-07-13 → 2026-08-30,
  77 symbols each, all with prices; identified as the only admissible panel.
- `brain/mean_reversion_screener.py` — read-only, to establish bar size
  (`barSizeSetting="1 day"`), the definition of `hit_rate`, and the trigger
  emission block.
- Measurement-error characterisation of the panel's `last_price` field
  (weekend-drift experiment and the m20 identity residual, both below).
- Trigger-file counts, session/day-of-week distribution, and the collapse from
  1,197 raw triggers to 367 unique (symbol, ET-date) pairs.

**Not seen:** any forward return, hit rate, adverse excursion, split result, or
calibration statistic. No outcome code had been run.

---

## Population and availability window (Rule 2)

- **Universe:** the 77 symbols carried in every SCREENER report over the window.
  76 of them produced at least one `to: TRIGGER` event.
- **Availability window:** 35 trading days, **2026-07-13 → 2026-08-28**. This is
  the panel, and it is shorter than the trigger log at both ends: the log runs
  to 2026-08-31, and horizons of 5-12 bars extend past the panel's last day.
- **This is a 7-week, single-regime sample.** Every SCREENER report in it is
  tagged `RISK_ON`. Nothing here speaks to behaviour in any other regime, and
  no result may be quoted as if it did.

---

## The instrument, and what it can and cannot resolve

### Bar definition — inferred, and stated as required

A "bar" is **one trading day**. `mean_reversion_screener.py:318` requests
`barSizeSetting="1 day"` over `BAR_DURATION = "2 Y"` with `useRTH=True`,
`whatToShow=ADJUSTED_LAST`. Every bar-denominated field in a trigger record —
`expected_revert_bars`, `half_life_bars` — is therefore in **trading days**, not
intraday bars. Corroborating: `expected_revert_bars` takes half-integer values
(8.5, 7.5, 6.5), exactly what `np.median` of integer bar counts produces.

### Price panel and its measurement error

The panel is the `last_price` field of each daily SCREENER report. It is a live
IB quote (`mktDataType=3`, delayed) captured post-close, **not** a settled close,
and it is measurably noisy. Two independent estimates, both computed before this
pre-registration:

1. **Weekend experiment.** US equities do not trade Saturday or Sunday, so the
   true Sat→Sun price change is exactly zero. Observed: N=539, sd **1.66%**,
   median |Δ| 0.36%, 27.8% of observations move more than 1%, tail to ±17%.
   Treating the two endpoints as independent draws gives per-observation
   sd_e ≈ 1.66/√2 = **1.17%**.
2. **m20 identity.** `target_price` is the 20-day mean of daily-bar closes, so
   `20·(m20_t − m20_{t−1}) = close_t − close_{t−20}` exactly. Residual of that
   identity against the `last_price` panel: N=1,155, sd 1.35% → sd_e ≈ **0.96%**.

Both land at **sd_e ≈ 1.0-1.2% per price observation.** By contrast
`target_price` and `dollar_vol_20d` are byte-identical 77/77 across every
weekend — the daily-bar cache is sound; **the live quote is the defective
field.** That matters twice over, because the same field is what the state
machine computes `z_now` from and what each trigger record stamps as `price`.

Consequences, fixed here so they are not rediscovered as findings:
- **Terminal return over a 6-9 bar horizon is well conditioned.** Noise variance
  is ~2·(1.1%)² ≈ 2.4 %% against a true 7-day variance of ~(2.1%·√7)² ≈ 31 %%,
  i.e. under 10% of the total. Means are near-unbiased.
- **Touch-based hit rate and maximum adverse excursion are max/min statistics
  over the path and are therefore biased *upward* by noise**, in opposite
  directions for the two quantities. Both are reported with that bias stated.
- **The panel is closes-only.** No intraday high/low. Target touches that
  happened intraday and reversed are invisible, and true intraday MAE is deeper
  than anything measured here. This bias runs *opposite* to the noise bias.
  Neither is corrected; both are declared.

### What this instrument cannot resolve, at all

- **Intraday path.** Nothing about fills, intrabar stops, or intraday MAE.
- **Any horizon shorter than one trading day.**
- **Triggers after 2026-08-28** — no forward panel exists.
- **Whether a trade was executable** at the stamped price.
- **Regimes other than RISK_ON.**

---

## Method (fixed before results)

1. **Entry timing, no look-ahead.** Each SCREENER file carries `generated_at`.
   A trigger's entry bar is the **first panel trading day whose `generated_at`
   is at or after the trigger's `ts`**. A trigger fired at 10:30 ET enters at
   that day's close; one fired at 20:30 ET, after the snapshot, enters the next
   day's close.
2. **Horizon.** `H = round(expected_revert_bars)` trading days, computed
   separately for `H_hl = round(half_life_bars)`. Bars 1…H after entry.
3. **Censoring.** A trigger whose `entry_idx + H` exceeds the last panel day is
   **excluded** from horizon statistics and counted as censored. No truncation,
   no extrapolation.
4. **Direction.** `signed_return = sgn · (P_t − P_entry)/P_entry · 100`,
   `sgn = +1` for LONG, `−1` for SHORT.
5. **Target hit.** LONG: any close ≥ `target` in bars 1…H. SHORT: any close ≤
   `target`. Close basis only.
6. **MAE.** The most negative `signed_return` over bars 1…min(hit_bar, H).
7. **Net.** `realised_return − cost_round_trip_pct`, the record's own cost.
8. **Two entry-price conventions, both reported.** `panel` (the panel price at
   the entry bar) and `record` (the trigger record's own `price` field). Their
   difference is a direct measurement of quote contamination at the moment of
   firing; `panel` is primary, because a corrupt entry price mechanically
   manufactures apparent reversion.

### Splits (pre-specified, ET)

- **(a)** RTH 09:30-16:00 vs outside. Weekend-dated triggers are broken out
  separately, not folded into "outside".
- **(b)** First 10 minutes, 09:30-09:39, vs the rest of RTH.
- **(c)** `spread_source` CS_EST vs IB_LIVE.

### Unit of analysis and uncertainty

1,197 raw `to: TRIGGER` records collapse to **367 unique (symbol, ET-date)
pairs** across 43 dates and 76 symbols; one pair fired 22 times. Raw records are
not independent observations and will not be treated as such.

- **Primary unit:** the unique (symbol, ET-date) pair, first record kept.
- **Uncertainty:** 10,000-draw bootstrap **resampling whole ET dates**, which
  carries both the same-day cross-sectional correlation and the overlap between
  windows on adjacent triggers. Seed 20260831, fixed.
- Raw per-record counts are reported alongside, labelled as such, and never used
  for an interval.

---

## Pre-registered rule — forward claim only

The single confirmatory question: **on the covered subset, does a trigger have
positive expectancy net of its own stamped round-trip cost?**

> **PASS** if the mean net realised return at `H = round(expected_revert_bars)`,
> over de-duplicated triggers with a complete uncensored horizon, entry on the
> `panel` convention, is **> 0** *and* the 90% date-clustered bootstrap interval
> **excludes zero**.
>
> **FAIL** if the interval contains zero.
>
> **KILL** if the mean net return is **< −0.5 pp** and the 90% interval lies
> entirely below zero.
>
> **INCONCLUSIVE** if fewer than **100** de-duplicated uncensored triggers
> survive QC — the sample cannot discriminate and no verdict is issued.

Adjudication is on the **primary cell only**: de-duplicated, uncensored, `panel`
entry, `H = round(expected_revert_bars)`. The splits are exploratory and carry
no PASS/FAIL. They are reported because they are what the operator asked for,
and they are labelled exploratory wherever they appear.

**No threshold in this file may be revised after results are seen.** If the rule
turns out to have been the wrong one, that is a new study with a new ID.

## Trials

**1 confirmatory configuration committed** (the rule above). The splits are
descriptive slices of that single configuration, not separately optimised
variants; no parameter is searched, no threshold is tuned. Per Rule 3 the
correction base is the cumulative registry total **106,101 + 6 committed = 
106,107**, not a per-study count.

## Kill condition for the instrument itself

If the panel's measurement error is later shown to be larger than the
1.0-1.2% estimated here — for instance if `last_price` is found to be stale for
whole sessions rather than intermittently — every touch-based and excursion
number in this study is void, and the terminal-return numbers need re-derivation.
The weekend experiment is the standing test; it is cheap and re-runnable.
