# S003 — Report: the naked VIX-MR signal

**Run:** 2026-08-30 · **Runner:** `run_s003.py` (written before results were seen)
**Configurations evaluated:** 1 · **Pre-registration:** `PREREG.md`, unedited

---

## Verdict: **KILL**

Both binding conditions of the pre-registered kill threshold are met, and not narrowly.

| Kill condition (PREREG) | Threshold | Observed | Met |
|---|---|---|---|
| Pooled OOS daily Sharpe | ≤ −1.0 | **−11.605** | yes |
| Pooled OOS net expectancy, 1-tick slippage | < 0 | **−$11.27 / trade** | yes |

`validation_funnel.py` returns **FAIL** — (a) Sharpe FAIL, (e) deflated Sharpe 0.0, (f) expectancy FAIL, 2× cost stress `FAILS_2X`.

**This is Reading B.** The 2026-08-03 walk-forward FAIL was not substantially a selection artifact. Retire the VIX-MR book. The standing kill condition in `CONVERGENCE_2026-08-13.md` fires.

---

## The decisive number is in-sample, not out-of-sample

The study was designed to separate two readings of the 2026-08-03 result. It separates them, but not through the channel anyone expected.

| Naked fold | Train window | **IS Sharpe** | IS trades |
|---|---|---|---|
| 1 | 2026-04-02 → 2026-05-01 | **−11.808** | 431 |
| 2 | 2026-04-14 → 2026-05-13 | **−15.783** | 407 |
| 3 | 2026-06-04 → 2026-07-03 | **−14.336** | 457 |
| 4 | 2026-06-16 → 2026-07-15 | **−14.174** | 409 |

**The naked signal loses money in sample, in every fold, on 400+ fitted trades each.** No out-of-sample argument is needed and none is being made. On the data it was fitted to, a fixed-width Bollinger fade on VIX does not make money.

That retires Reading A directly. Reading A held that mean IS Sharpe **+1.96** inverting to OOS **−1.37** was the fingerprint of a real signal destroyed by search. It was not. Strip the search away and in-sample performance does not fall to zero — it goes to **−14**. The +1.96 was not a signal that selection degraded; it was **manufactured entirely by selecting the best of 216 configurations per fold.** There was nothing underneath it to destroy.

---

## Like-for-like: the two folds that are exactly comparable

The archive's second segment (2026-06-04 → 2026-07-30) is byte-identical to the one used on 2026-08-03, so two folds have precisely the same train and test windows in both runs. No adjustment, no interpolation.

| Test window | Dressed OOS SR | Naked OOS SR | Dressed trades | Naked trades | Dressed IS SR | Naked IS SR |
|---|---|---|---|---|---|---|
| 2026-07-04 → 07-15 | −1.915 | **−23.084** | 43 | 167 | +4.295 | −14.336 |
| 2026-07-16 → 07-27 | −1.790 | **−45.052** | 35 | 185 | +2.415 | −14.174 |

Removing the dressing makes the result **an order of magnitude worse**, on the same days, on the same tape.

The gates and the selected band width were never hiding an edge. **They were the only thing limiting the bleed** — by declining roughly three out of every four trades the naked signal wants to take.

---

## Pooled OOS record

| Metric | Naked (this study, 1 config) | Dressed (2026-08-03, 1,080 selections) |
|---|---|---|
| OOS trades | 636 | 187 |
| Net P&L, pre-slippage | **−$1,002.60** | −$61.18 |
| Net P&L, 1-tick slippage | **−$7,168.60** | −$1,902 |
| Win rate | **11.64%** | 26.2% |
| Profit factor | **0.277** | 0.793 |
| Avg trade | **−$1.58** | −$0.33 |
| Daily Sharpe | **−11.605** | −1.372 |
| Max drawdown | 10.4% | 1.33% |
| Folds scored | 4 of 4 | 5 of 5 |

**Reshuffle returned ROBUST — and it means what it meant last time.** 500 bootstrap reshuffles put observed drawdown 10.4% against P95 10.31%. Per PREREG threat 4, this is not a positive signal: a reliably losing curve has a shallow drawdown because it never wins enough to have something to give back. Recorded as the threat anticipated.

---

## Threat 5 fired: the archive is not the 2026-08-03 archive

Checked at runtime before results were produced, and reported whether or not it was convenient.

| | 2026-08-03 | 2026-08-30 |
|---|---|---|
| Segment 1 | 2026-03-20 → 2026-05-29 · 49 trading days | **2026-04-02 → 2026-05-29 · 40 trading days** |
| Segment 2 | 2026-06-04 → 2026-07-30 · 39 trading days | 2026-06-04 → 2026-07-30 · 39 trading days |
| Folds | 5 | 4 |

Segment 1 has **lost nine trading days off its front**. `vix_1_min_2026_03_26_to_2026_05_20.parquet` now begins 2026-04-02, where the run that produced the −1.37 saw data from 2026-03-20.

**Consequence, stated plainly:** the pre-registered comparison — "the same 5 folds over the same 128-day archive" — **could not be satisfied and was not.** The PREREG's remedy contemplated an archive that had *grown* ("truncated if it has since grown"); a shrunken archive has no remedy. What is reported instead is the naked run on the archive that exists, plus the two-fold like-for-like above, both labelled as such. The verdict does not rest on the non-comparable folds: the in-sample result is negative in all four, including both identical ones.

**Separately — the cache is half synthetic.** `archive_loader` reports **8,123 of 15,611 bars carry proxy VVIX** (VIX × 4.5) and **7,835 carry proxy VIX3M** (VIX × 1.05). Every prior run that armed `max_vvix` or `min_term_structure_slope` — including all 1,080 selections on 2026-08-03 — was judging those two gates against fabricated inputs on roughly half the tape. This study is unaffected: the naked configuration has both gates off by construction.

---

## Configuration and pins

```
bb_period 20 · bb_std_multiplier 1.5 · stop_loss_pct −0.40
peak_give_back_frac 0.55 · min_entry_premium 0.0
max_vvix 999.0 (off) · min_term_structure_slope −999.0 (off)
```

Entanglement 1 (regime classifier scaling band width, `backtest_engine.py:419-425`) pinned by forcing `classify()` to return `(RISK_ON, 2.0)`, making `_regime_scale` exactly 1.0. Assertion in `run_s003.py` confirms the patch is in force before any bar is processed.

Entanglements 2, 3 and 4 are **not reachable from the backtest path** — the intl profile, bootstrap seeding and learner override all live in `vix_mean_revert_brain.py` startup, not in `run_backtest_with_config`. Recorded rather than silently skipped. `walk_forward.py` was not modified; `run_s003.py` calls `run_walk_forward()` with a one-element combos list, so the engine, fold builder, metrics and the 2026-08-03 fold-boundary fix are identical by construction. IS/OOS disjointness asserted per fold at runtime.

---

## What this licenses, and what it does not

**Licensed.** Retire the VIX-MR book. Record the kill in `REGISTRY.md`. Per `CONVERGENCE_2026-08-13.md`, the correct action now is to stop adding strategies and say so — **not to open a fifth line.**

**Not licensed — the one honest objection, stated for the record.** Threats 3 and 6 anticipated it: `bb_std_multiplier = 1.5` is a single inherited parameter, itself grid-optimised on 2026-05-18, and it is *tighter* than the 2.5 the sweep selected in every fold. A tighter band mechanically produces more entries on smaller dislocations, which is visible here as 4× the trade count at less than half the win rate. So this study establishes that **this** naked configuration has no edge; it cannot by itself distinguish that from "1.5 is a bad band width."

Two things bear on how much weight that objection deserves. It is not a near-miss — in-sample Sharpe of −14 across 1,704 fitted trades is not a parameter that needs nudging. And answering it means evaluating another configuration, which requires a **new pre-registered study**, because editing this one after seeing its result converts the test into a search. `CONVERGENCE`'s "what not to do next" item 2 counsels against exactly that, on the grounds that the cumulative ledger already stands at ~106,100 configurations against this tape and every additional trial permanently worsens the deflated-Sharpe benchmark for every future study.

**Not licensed — anything about fills.** Fills here remain Black-Scholes model-mid, which is optimistic. That was the largest anticipated threat (threat 1), and it cuts one way only: **real quote-based fills would make this worse, not better.** A result this negative on generous fills cannot be rescued by measuring fills honestly. The PASS branch that would have routed to fill work is not reachable.

**Trials.** 1. Cumulative before this study: ~106,100. After: **~106,101.**

---

*Written under `PROTOCOL.md`. `PREREG.md` was not edited. Artifacts: `run_s003.py`, `s003_walk_forward.json`, `s003_funnel.json`, `s003_reshuffle.json`.*
