# S002 — Pre-registration: does the sector layer's dynamic universe earn its place?

**Written:** 2026-08-13
**Status:** written before results were examined · **not to be edited after**
**Registry status:** REGISTERED in `REGISTRY.md` 2026-08-29 on operator approval.
Part A (exploratory diagnostic) ran 2026-08-13; the binding Part B rule below
is **not yet adjudicated**.

> Editing this file after seeing results converts a test into a search. If the
> rule turns out to be wrong, open a new study and record in `REGISTRY.md` that
> it was motivated by this one's outcome.

---

## Scope note — this study was re-aimed before it was written

The operator's request was "recalibrate the `MIN_TICKERS` / `TURNOVER_MAX` /
`TICKER_VOL_MULT_MIN` thresholds so the sector scanner stops failing its gates."

That study is **not written here, deliberately.** Lowering `MIN_TICKERS` from 3
to 1 and raising `TURNOVER_MAX` from 70% to 100% would make
`_dynamic_universe.json` write every night, and would demonstrate nothing except
that gates removed no longer fire. `PROTOCOL.md` Rule 1 names that move
precisely: *changing a threshold after seeing results converts a test into a
search.* The gates are behaving exactly as designed — they are refusing to
publish a universe the filter stack could not populate. That is the gate
working, not the gate malfunctioning.

The prior question is whether the published universe is worth having at all. If
it is not, the thresholds are irrelevant and the correct action is to retire the
layer, not to loosen it. So that is what this study asks.

---

## Question

Does the universe published by `brain/sector_flow_scanner.py` cause
`brain/antigravity_scanner.py` to propose measurably better setups than the
hardcoded `TECH_UNIVERSE_FALLBACK` it currently runs on?

## Why it matters

Three decisions hang on it:

1. Whether to recalibrate the sector scanner's thresholds, retire the scanner,
   or leave it dark.
2. Whether `brain/universe_selection.py` (unwired, statistically far more
   rigorous) should replace it as the Sector layer.
3. Whether antigravity's Ticker layer is currently degraded. As of
   2026-08-13 08:48 ET it is running the fallback: its `ranking` contains
   `PLUG`, a `TECH_UNIVERSE_FALLBACK` member absent from the last published
   dynamic universe (`PLTR`, `SNAP`, `PCAR`).

## Hypothesis

**H1 (directional):** setups proposed from the dynamic universe have a higher
realised forward edge than setups proposed from the fallback universe, measured
on the same sessions.

**H0:** no difference, or the fallback is better.

The direction matters. A sector-rotation universe that merely *changes* what
antigravity looks at, without improving it, is churn — and churn with an IBKR
data cost.

## Population and availability window

- **Universe under test:** the 110 tickers in `SECTOR_TICKERS`
  (`sector_flow_scanner.py:104-116`), 10 per sector across 11 sector ETFs, plus
  the 10 names in `TECH_UNIVERSE_FALLBACK` (`antigravity_scanner.py:38`).
- **Benchmark instruments:** the 11 SPDR sector ETFs + SPY.
- **Availability:** XLC launched 2018-06; XLRE launched 2015-10. Both are inside
  the 20-day lookback the scanner uses, so availability does not bind here — but
  see the external-evidence note below, where it binds hard.
- **External evidence relied upon:** none directly. Recording explicitly, per
  Rule 2, that the AI-Pathways 478-survivor / 64%-mean-reversion result **does
  not** license this study's premise. That result was established on 30 assets
  with >10 years of history, on daily bars, testing directional strategies. It
  says nothing about sector-rotation candidate generation, nothing about the
  newer instruments in this universe, and nothing about intraday setups. It must
  not be cited in this study's report.

## Prior result that constrains the interpretation

`universe_selection.jsonl` (schema `athena_universe_selection_v1`, run
`20260807T051955Z`, 80 records) tested 77 midcap names for net-of-cost mean
reversion with a fit/verify split and Benjamini–Hochberg FDR control at q=0.10.

**All 80 were rejected** — 77 `FAILED_FDR`, 3 `NO_DATA`. Zero survived BH, zero
survived BY, zero were verify-positive.

This is not the same question — that study asked "does this name mean-revert
profitably net of cost," this one asks "does flow-based candidate generation
improve setup quality." But it is the most rigorous attempt yet made on adjacent
ground, and it came back empty. Pre-registering the consequence now, so it
cannot be argued away later: **if this study also fails, the combination should
be read as evidence against the affordable-equity-mean-reversion premise
generally, not as two unrelated misses.**

## Data

| Input | Path | Admissibility |
|---|---|---|
| Gate-failure record | `_dynamic_universe.err` | all records ≥ 2026-07-10 (the wire-up date); earlier `--dry-run` records excluded as development noise |
| Last published universe | `_dynamic_universe.json` | single record, 2026-08-04T16:30 ET |
| Antigravity proposals | **DOES NOT EXIST** — see Blocking dependency | — |
| Sector/ticker bars | IBKR `reqHistoricalData`, 20D daily, `useRTH=True` | RTH-only bars; partial-session bar dropped per `load_ticker_quotes` lines 196-205 |

**Excluded at Qualify:** any scanner run whose `argv` contains `--dry-run`
(development iterations of 2026-07-09, 5 records). Any run predating the
2026-07-10 Step 5 wire-up. Any bar set failing `sanitize_etf_bars`.

## Blocking dependency — stated in advance

**`antigravity_scanner.py` writes no journal.** It writes only
`_antigravity_state.json`, which is overwritten in place every tick. There is no
append-only record of what it proposed, when, on which universe, or what
happened next. `grep` for `jsonl|journal|schema` in that file returns nothing.

Therefore the confirmatory test below **cannot run today.** This is stated here,
before results, so that the eventual `NOT MEASURABLE` verdict is a
pre-registered outcome and not a retrofitted excuse — the same shape as S001.

Step 0 is building the journal. Per `CLAUDE.md` that is a change, not a study,
and needs operator sign-off: append-only JSONL, `schema:
athena_antigravity_proposal_v1`, one record per proposal carrying at minimum
`{schema, ts_et, symbol, universe_source: "dynamic"|"fallback",
universe_file_ts, regime, z_score, bb_width, confidence, market_state}`.

## Method

**Part A — diagnostic (EXPLORATORY, runnable today).**
Establish which filter is the binding constraint. `sector_flow_scanner.py`
already prints per-filter rejection counts (`rej_price_hi`, `rej_price_lo`,
`rej_vol`, `no_quote`, lines 415-424) and already has a `--dry-run` flag that
computes everything and writes nothing. Run:

```
python -m brain.sector_flow_scanner --dry-run
```

`analyze.py` in this folder parses that output plus `_dynamic_universe.err` and
tabulates the funnel. **Read-only, writes only inside this study folder.**
Labelled exploratory throughout; it generates the hypothesis for Part B's
threshold arm, it does not test one.

**Part B — confirmatory (BLOCKED on the journal).**
Once the journal exists, run both universes concurrently — antigravity evaluates
the dynamic list and the fallback list on the same tape, tagging each proposal
with `universe_source`. No capital, no orders; proposals only. Compare realised
forward returns at the proposal's own horizon.

## Decision rule — BINDING

> The sector layer advances only if **≥ 60 paired proposal-days** (≥ 30 per
> universe arm), RTH-only, under a single frozen configuration
> (`ATHENA_FREEZE_PARAMS=1`), show the dynamic-universe arm's median realised
> forward edge exceeding the fallback arm's by **≥ 0.15 percentage points net of
> modelled round-trip cost**, with the sign of the difference stable across a
> 1,000-draw block bootstrap at the 90% level.

**Kill threshold:** if the dynamic arm's median net edge is **≤ 0** while the
fallback arm's is **> 0**, retire `sector_flow_scanner.py` as the Sector layer
and delete its `run_eod_learn.bat` Step 5 wire. Revisiting would require a
different scoring basis entirely — not a reweighting of the same three
components.

**Threshold recalibration is explicitly out of scope until this rule is
adjudicated.** If the layer PASSes, threshold tuning becomes a legitimate
follow-on study (S00N, new ID). If it FAILs or KILLs, the thresholds never
mattered.

**If the sample is not reached:** verdict is `INCONCLUSIVE` or `NOT MEASURABLE`.
Not an extension of the window, not a relaxation of the pairing requirement.

## Trials

Configurations this study evaluates: **2** (dynamic universe, fallback
universe). No parameter search — that is the point of the scope note.

Cumulative total from `REGISTRY.md` before this study: **~106,100**.
Any selection statistic uses 106,100 + 2.

Part A's funnel diagnostic evaluates **0** configurations — it is an audit of a
single fixed configuration, like S001.

## What each outcome licenses

| Outcome | What follows |
|---|---|
| **PASS** | The Sector layer earns its place. Threshold recalibration becomes a legitimate follow-on study. Does **not** license live capital — antigravity proposals are still not order flow. |
| **FAIL** | The layer does not improve setup quality. Leave it dark; do not loosen gates. Reconsider `universe_selection.py` as the Sector layer instead. |
| **KILL** | Retire `sector_flow_scanner.py`, remove Step 5, correct the cast table. Record alongside the `universe_selection.jsonl` all-reject result as converging evidence. |
| **NOT MEASURABLE** | Expected today. Says nothing about the layer, everything about the missing journal. Licenses exactly one action: build the journal. |

## Threats to validity anticipated in advance

1. **Survivorship in `SECTOR_TICKERS`.** The list was hand-curated 2026-07-13
   from names that looked interesting *then*. It is not a point-in-time-correct
   sector membership snapshot. Any edge found may be curation hindsight. This
   is the most serious threat and cannot be fully removed without a
   point-in-time constituent source.
2. **The fallback is not a neutral control.** `TECH_UNIVERSE_FALLBACK` was also
   hand-picked, and earlier. Both arms are curated; the comparison is
   curation-vs-curation, not signal-vs-noise.
3. **Partial-bar contamination.** `load_ticker_quotes` drops today's bar
   pre-16:00 ET, but Step 5 fires at 16:30 ET — inside the window where the
   16:00 bar may still be settling. Volume ratios could be understated, which
   would itself explain chronic `universe size < 3`. Part A must check this
   before any threshold is blamed.
4. **Six days of starvation is a small, non-random sample.** 2026-08-05 through
   2026-08-12 were six consecutive `universe size 1-2 < 3` failures. If that
   period was unusually low-dispersion, the funnel diagnostic generalises poorly.
5. **Regime confound.** `_dynamic_universe.json` recorded `GLOBAL_RISK_ON`; if
   the whole test window sits in one regime, the result is regime-conditional
   and must be reported as such.
6. **No cost model for the equity leg yet.** The 0.15pp threshold assumes a
   round-trip cost model that `universe_selection.py` has
   (`cost_round_trip_pct`, `spread_source: CS_EST`) but antigravity does not.
   Borrowing it across is an assumption, and is recorded here as one.
