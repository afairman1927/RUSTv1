# S008 — Geopolitical-Catalyst-Gated VIX Mean Reversion

**Pre-registered:** 2026-09-06  
**Status:** BLOCKED — awaiting Polygon.io API integration (data not yet available)  
**Cumulative trial base at registration:** 106,101 (from REGISTRY.md) + 6 committed-but-unevaluated = **106,107**

---

## Background

S003 killed the unconditional VIX-MR signal (naked z-score on spot VIX Bollinger bands, OOS
Sharpe −11.6, KILL). The failure mode: the signal fires on *all* VIX extremes regardless of
why VIX moved. A geopolitical noise spike (head-of-state threat that markets learn to discount
within 30–60 minutes) has a different reversion profile than a structural macro shift.

This study tests whether gating on an observable catalyst proxy produces a subset with a
positive edge — specifically: energy-sector liquidity anomaly + oil-proxy spike + VIX spike,
all within a narrow intraday window.

**Instrument:** VIX index options (CBOE). Rationale: Section 1256 contracts receive 60/40
long/short capital gains treatment regardless of hold time. For a fast (15–60 min) reversion
trade, this is a meaningful tax edge over equity options. The brain buys PUTS into a VIX
spike (bet on reversion); CALLS are excluded from this study scope.

**Futures access note:** Crude oil futures (CL) would be the direct instrument for the
geopolitical move. Account does not have futures access. This study uses VIX options on the
secondary reaction, not the primary oil move.

---

## Hypothesis

On sessions where all three catalyst conditions are jointly met within a 30-minute window
during US RTH (09:30–16:00 ET):

1. **Oil proxy spike:** USO (US Oil Fund ETF) intraday move ≥ +1.5% within any 30-minute bar
2. **Energy flow gate:** XLE or XOP intraday volume ≥ 2.0σ above their rolling 20-session
   average at the time of the VIX spike
3. **VIX spike:** VIX moves ≥ +8% within 15 minutes of conditions 1 and 2

…then VIX reverts to within 3% of its pre-spike level within 60 minutes of the spike peak
at a rate **≥ 70%** and at least **10 percentage points above the unconditional baseline**
(unconditional = the rate at which VIX reverts within 60 minutes on all sessions in the same
data window, regardless of catalyst).

**One configuration.** No parameter tuning; thresholds (1.5%, 2.0σ, 8%, 60-min, 3%) are
fixed here and may not be changed after data access begins.

---

## Population and availability window

- **Universe:** All US RTH sessions, January 2024 – August 2026
- **Data required:**
  - 1-minute bars: VIX index, USO, XLE, XOP
  - Source: Polygon.io free tier (5 req/min; 2-year lookback at free tier)
  - IBKR historical data cannot supply intraday VIX at the resolution needed
- **Exclusions:** Sessions where Polygon returns <390 bars for VIX (incomplete session — do
  not impute)
- **Point-in-time:** All conditions use only information available at the time of the spike.
  No look-ahead. Volume σ baseline computed from the 20 sessions ending the day *before* the
  event session.

---

## Decision rule

The study **PASSES** if and only if both:

- (i) Catalyst-gated reversion rate ≥ **70%** on the holdout set
- (ii) Catalyst-gated rate exceeds the unconditional baseline by ≥ **10 pp**

on a minimum of **30 catalyst events** in the holdout set.

If fewer than 30 events qualify in holdout, the verdict is **NOT MEASURABLE** — do not
relax the event count requirement or redefine the catalyst window to reach 30.

The study **KILLS** if the catalyst-gated rate is *below* the unconditional baseline (i.e.,
gating makes things worse, not better).

The study is **INCONCLUSIVE** if the gated rate beats baseline but does not reach 70%.

---

## Holdout split

- **Development set** (exploratory, may look): 2024-01-01 – 2025-06-30
- **Holdout set** (confirmatory, one shot): 2025-07-01 – 2026-08-31

The decision rule applies to the holdout set exclusively. Development set findings may be
reported as exploratory but may not change the decision rule.

---

## Multiple-testing correction

This study evaluates **1 configuration**. Running total at registration: 106,107 (base)
+ 1 (this study) = **106,108** cumulative configurations. Any deflated Sharpe or
FDR-corrected p-value must use 106,108 as the denominator, not 1.

---

## Blocked on

1. **Polygon.io API integration** — no intraday USO/XLE/XOP/VIX history available in the
   current stack. A dedicated Polygon data-fetching module must be built and validated
   (including a `--self-test` and a `data_manifest.json` before any analysis is run).
2. **VIX intraday bars** — the running brain has a 60-sample 1-minute buffer; this is not
   a persistent archive. The Polygon free-tier `/v2/aggs/ticker/VIX/range/1/minute/{from}/{to}`
   endpoint provides historical 1-min VIX bars.

When both blockers are resolved, open the development set. Do not touch holdout until
development analysis is complete and the decision rule is confirmed unchanged here.

---

## Connection to architecture roadmap

The Polygon agent (planned, not yet built) will provide the data feed for this study.
BioBERT (planned, not yet built) is a separate agent for FDA/biotech signals and shares
the Polygon news-sentiment feed. Neither is a prerequisite for writing this PREREG —
they are prerequisites for running it.

If a Polygon API key is obtained and the agent is built, update the blocked status above
and note the date data collection begins. The holdout set must remain untouched until
development analysis concludes.

---

*Pre-registered 2026-09-06 per PROTOCOL.md. Append findings below this line only; do not
rewrite the hypothesis or decision rule. A failed or inconclusive study is a completed
study — record the verdict honestly.*
