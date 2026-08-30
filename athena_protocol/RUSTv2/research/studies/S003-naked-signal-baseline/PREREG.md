# S003 — Pre-registration: does the VIX-MR signal have an edge when run naked?

**Written:** 2026-08-13
**Status:** written before results were examined · **not to be edited after**
**Registry status:** REGISTERED in `REGISTRY.md` 2026-08-29 on operator approval.
Not yet run.

> Editing this file after seeing results converts a test into a search. If the
> rule turns out to be wrong, open a new study and record in `REGISTRY.md` that
> it was motivated by this one's outcome.

---

## Question

Run with regime pinned, bootstrap seeding off and learned overrides off — one
configuration, no grid — does the VIX mean-reversion signal produce a
non-negative out-of-sample Sharpe on the same 128-day archive and the same five
folds that returned **−1.37** for the 216-combo sweep on 2026-08-03?

## Why it matters

`REGISTRY.md` lists this as the highest-value open study, blocked on nothing.
It is the only test that can distinguish two readings of the 2026-08-03 FAIL
that look identical from the outside:

- **Reading A — the search destroyed it.** Mean IS Sharpe **+1.96** inverting to
  OOS **−1.37**, with winning parameters that do not persist across folds
  (`stop_loss_pct` flipping −0.20/−0.60, `max_vvix` 120/100), is the textbook
  signature of fitting noise. Under this reading the signal was never tested —
  1,080 selections were.
- **Reading B — the signal has nothing.** The strategy is simply unprofitable
  and the sweep merely confirmed it expensively.

`VALIDATION_REORDER_2026-08-03.md:152-155` explicitly declines to choose between
these, and says so in its own words: the FAIL "does NOT prove the underlying
mean-reversion idea is dead." Three months of work rest on which reading is
true, and nothing since has resolved it.

**Decision that hangs on it:** if Reading B, the VIX-MR book closes and the
standing kill condition in `CONVERGENCE_2026-08-13.md` fires. If Reading A, the
next step is real quote-based fills, not another parameter hunt.

## Hypothesis

**H1:** with exactly one pre-specified configuration and no selection, pooled OOS
daily Sharpe is **≥ 0.0** — i.e. the 2026-08-03 result was substantially a
selection artifact.

**H0:** pooled OOS Sharpe remains negative even with selection removed — the
signal itself is unprofitable on this archive.

Direction stated: I expect the naked result to be *better than −1.37 but still
below the funnel's 0.5 promotion bar*. Recording that expectation now so it can
be scored against the outcome.

## What "naked" means — exactly

Four things are entangled with the signal today. All four are pinned. Located by
inspection of `brain/vix_mean_revert_brain.py`:

| # | Entanglement | Location | Pinned to |
|---|---|---|---|
| 1 | Regime classifier scales band width | `:1015` `regime, multiplier = self.regime_classifier.classify(...)` | `multiplier = 1.0` |
| 2 | Intl profile scales band width again | `:1025` `snap.bb_std_multiplier = multiplier * self.intl_profile.bb_std_multiplier_scale` | `scale = 1.0` |
| 3 | Bootstrap seeding overwrites `BB_STD_MULTIPLIER` and `COOLDOWN_SEC` at startup | `:184-213` | not applied |
| 4 | Learner override takes highest precedence over `BB_STD_MULTIPLIER` | `:225-246` | not applied (`ATHENA_FREEZE_PARAMS=1` already blocks this at `:238`) |

With all four pinned, `BB_STD_MULTIPLIER` sits at its declared constant **1.5**
(`:154`) for every bar of every fold. That is the naked signal: a fixed-width
Bollinger fade on VIX, nothing else.

**Note on a known bug, recorded so it is not mistaken for a finding.**
`_sized_qty` (`:1170-1180`) reads `self.intl_regime_profile` where the attribute
is `self.intl_profile`, so the intl *size* multiplier is permanently 1.0. This
is the deliberately-unfixed bug in `CLAUDE.md`. It means position sizing is
*already* naked and requires no pinning — but band width at `:1025` uses the
correct attribute and **is** live, so entanglement 2 is real and must be pinned.
Do not "fix" the sizing bug as part of this study; it changes live behaviour and
would break comparability with the 2026-08-03 run.

## Population and availability window

- **Instrument:** VIX options, IBKR. One instrument, no universe selection.
- **Archive:** the same 128-day stitched 1-minute archive used on 2026-08-03.
  Same folds, same boundaries. If the archive has grown since, **it must be
  truncated to the original window** — otherwise this is not a comparison.
- **Availability:** VIX options long predate the window; availability does not
  bind.
- **External evidence relied upon:** **none.** Explicitly recording, per Rule 2,
  that the AI-Pathways 478/524 result must not be cited in this study's report.
  It was established on 30 assets with >10 years of history, on daily bars,
  testing directional strategies — it cannot speak to an intraday VIX-options
  configuration. Citing it here would be a protocol violation.

## Data

| Input | Admissibility |
|---|---|
| 128-day stitched 1-min archive | as used 2026-08-03, unchanged, truncated if it has since grown |
| fold definitions | the same 5 folds; test windows start **the day after** training ends |

**Excluded at Qualify:** nothing new. This study deliberately inherits
2026-08-03's admissibility decisions wholesale, because changing them would
break the comparison that is the entire point.

**Contamination check that must be re-asserted at runtime:** the fold-boundary
bug fixed on 2026-08-03 — `backtest_engine.py:357-359` treats `data_end_date`
as INCLUSIVE, so `test_start = train_end` put one full trading day in both the
selection and OOS sets. The run must assert IS/OOS disjointness and fail loudly
if violated. The original self-test could not catch this (it used a half-open
bound); confirm the rewritten assertion is the one in force before trusting any
number.

## Method

1. Pin entanglements 1–4 as tabulated above. Set `ATHENA_FREEZE_PARAMS=1`.
2. Run `walk_forward.py` over the same archive and folds with **a single
   configuration** — no grid, no selection step. The "winner" is the only entrant.
3. Score pooled OOS through `validation_funnel.py`, including the 2× cost stress.
4. Run `trade_reshuffle.py` for a robustness read, interpreted with the caveat
   below.
5. Report naked OOS alongside the 2026-08-03 dressed OOS in one table.

**Unverified dependency — flagged honestly.** `walk_forward.py`,
`validation_funnel.py`, `trade_reshuffle.py` and `backtest_engine.py` live in
the research tree (`athena_protocol/brain/`, one level above `RUSTv2/`), which
was **not accessible in this session** — only `RUSTv2/` is mounted. Their
interfaces are named from `VALIDATION_REORDER_2026-08-03.md:72-89`, not from
reading the source. **Confirm the single-configuration path exists before
running**: if `walk_forward.py` requires a grid and cannot accept one config, it
needs a one-line change, and that change must be made *before* results are seen.

## Decision rule — BINDING

> The naked VIX-MR signal advances only if, on the pooled OOS record from the
> same 5 folds over the same 128-day archive, with **exactly one configuration
> evaluated**, both hold: **(i) pooled OOS daily Sharpe ≥ 0.0**, and **(ii)
> pooled OOS net expectancy ≥ 0 under 1-tick slippage**.

**Why 0.0 and not the funnel's 0.5.** This is a *diagnostic* baseline, not a
promotion test. The question is whether the signal has any edge at all once
selection is removed — not whether it is good enough to trade. A naked Sharpe of
+0.2 would fail the promotion funnel and still be the most important result in
this repository, because it would establish Reading A. Promotion still requires
all four gates in `PROTOCOL.md`; nothing here shortcuts them.

**Kill threshold:** if pooled OOS Sharpe is **≤ −1.0** *and* net expectancy is
negative under 1-tick slippage, the signal — not the search — is the problem.
Retire the VIX-MR book. Revisiting would require a different signal
specification, not a reparameterisation of this one. This fires the standing
kill condition recorded in `CONVERGENCE_2026-08-13.md`.

**If the sample is not reached:** the 128-day archive yields what it yields.
If OOS trades fall below the funnel's filter (d) trade-count minimum, the verdict
is `INCONCLUSIVE` and must state the archive length that would suffice. Not an
extension of the window, not a re-fold to manufacture trades.

## Trials

Configurations this study evaluates: **1.**

That is the single most important line in this document. Cumulative total from
`REGISTRY.md` before this study: **~106,100**. Any selection statistic uses
106,101.

**Consequence, pre-registered so it cannot be claimed as a surprise:** with one
trial, the deflated-Sharpe correction that returned 0.0 against E[max SR] 0.73
across 1,080 trials barely bites. Deflated Sharpe will sit close to raw Sharpe.
This is not a loophole — it is the legitimate statistical reward for not
searching. But it also means a positive result here **cannot** be waved through
to live capital on the strength of a clean deflated Sharpe alone; the cumulative
~106,100 figure still describes how thoroughly this tape has been mined, and
`REGISTRY.md` says corrections must use the cumulative count.

## What each outcome licenses

| Outcome | What follows |
|---|---|
| **PASS** (Sharpe ≥ 0, net ≥ 0 w/ slippage) | Reading A confirmed — the 2026-08-03 FAIL was substantially selection. Next step is **real quote-based fills**, not a parameter hunt. Does **not** license live capital, does not clear any promotion gate. |
| **FAIL** (rule not met, above kill) | The naked signal is weak but not clearly dead. Most likely remaining confound is model-mid fills. Study the fill model next; do **not** re-tune parameters. |
| **KILL** (Sharpe ≤ −1.0 and negative under slippage) | Reading B. Retire the VIX-MR book, fire the standing kill condition, record in `REGISTRY.md`. Stop adding strategies. |
| **INCONCLUSIVE** | Archive too short for the fold structure to discriminate. State the length that would suffice; do not re-fold. |

## Threats to validity anticipated in advance

1. **Fills are still Black-Scholes model-mid.** Reality is worse. Every number
   this study produces is optimistic, and a marginal PASS may be an artifact of
   the fill model rather than of the signal. This is the single largest threat
   and it is *not* removed by going naked — it is the reason a PASS routes to
   fill work rather than to capital.
2. **128 days is four months, not fifteen years.** Five folds over that window
   are short. A naked result near zero should not be read as precision.
3. **The regime pin is itself a choice.** Pinning the multiplier to 1.0 with
   `BB_STD_MULTIPLIER = 1.5` selects one band width — and 1.5 was itself
   grid-search optimised on 2026-05-18 (`:154`). So "naked" is not free of all
   prior selection; it inherits one number from an earlier search. Recording
   this now because it will be tempting later to call the baseline assumption-free.
   It is not. It is one inherited parameter instead of 216 searched ones.
4. **Reshuffle ROBUST is not a positive signal here.** On 2026-08-03 it returned
   ROBUST only because the losses were small and consistent, and a reliably
   losing curve has a shallow drawdown. If this run also returns ROBUST with a
   negative Sharpe, it means the same thing and must be reported that way.
5. **Comparability depends on an unchanged archive.** If the stitched archive
   has grown or been re-stitched since 2026-08-03, the naked-vs-dressed
   comparison is invalid and the study must say so rather than compare anyway.
6. **A single configuration cannot distinguish "the signal works" from "1.5
   happens to be a good band width."** A PASS establishes that *this* naked
   configuration has non-negative OOS edge. Generalising beyond that requires
   the sensitivity work this study deliberately does not do — because doing it
   here would reintroduce the search.
