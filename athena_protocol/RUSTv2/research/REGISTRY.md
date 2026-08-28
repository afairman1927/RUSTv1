# Athena Study Registry

The index of every study run under `PROTOCOL.md`. Its purpose is that a question,
once answered, is never re-derived from scratch — the documented failure mode in
`ATHENA_RETROSPECTIVE_2026-07-21.md`.

---

## Studies

| ID | Question | Pre-registered rule | Verdict | Date | Artifacts |
|---|---|---|---|---|---|
| **S001** | Does the spread-capture shadow journal produce the evidence its own go/no-go gate requires? | ≥30 paired fill observations, RTH, current gate stack, median round-trip capture ≥0.25 of quoted spread net of fees | **NOT MEASURABLE** | 2026-08-07 | [`studies/S001-spread-capture-gate/`](studies/S001-spread-capture-gate/) |

---

## Cumulative trial ledger

Every configuration ever evaluated against Athena's data. Multiple-testing
corrections in any study must use the cumulative total from this table, not a
per-study count — the same tape has been searched repeatedly, and a per-study
count would understate the selection effect by orders of magnitude.

| Date | Source | Configurations | Data searched | Recorded in |
|---|---|---|---|---|
| ≤2026-08-03 | VIX-MR in-sample grid search | ~105,000 | ~55 days intraday | `VALIDATION_REORDER_2026-08-03.md:47` |
| recurring | Nightly counterfactual sweep | 108 per run | the tape just traded | `VALIDATION_REORDER_2026-08-03.md:49` |
| recurring | MR screener top-10 selection | 10 per run | trailing 2y | `VALIDATION_REORDER_2026-08-03.md:54` |
| 2026-08-03 | Walk-forward sweep (216 configs × 5 folds) | 1,080 | 128 days stitched archive | `VALIDATION_REORDER_2026-08-03.md:113` |
| 2026-08-07 | S001 | 0 — audit, no configuration search | 162 journal records | `studies/S001-spread-capture-gate/` |

**Running total: ~106,100 configurations**, excluding recurring sweeps whose
lifetime count is not tracked (a gap: the nightly 108-combo sweep has run
nightly since June and its true total is likely in the tens of thousands).

Consequence, recorded here so no future study forgets it: the 2026-08-03 sweep
computed its deflated Sharpe against **1,080** trials and still returned 0.0
against a benchmark E[max SR] of 0.73. Against the cumulative figure the
benchmark is materially higher, so that verdict is, if anything, generous.

---

## External evidence

Third-party results Athena leans on. Each row records the claim, its exact
source, and the population it was established on — Rule 2 of the protocol.

| Claim | Source | Population it was established on | Caveat |
|---|---|---|---|
| Mean reversion is the only strategy family with positive average out-of-sample Sharpe; 304 of 478 survivors (64%) are mean reversion | AI-Pathways, "Claude Tested Over 9,000 Trading Strategies"; transcript `School/_video_nLQhKkjkuWI_transcript.txt:292-308` | 30 assets, 2010–2025, daily bars, 9,120 backtests. The 478 figure is the 524 six-filter survivors **restricted to assets with >10 years of history** — the source names XLC (launched mid-2018) as excluded. | **Does not cover newer instruments**, including much of the leveraged-ETF complex and its more recent options liquidity. **Does not cover execution edges** — it validated directional daily-bar strategies, not spread capture. Supports MR as a family; does not transfer to either gap unaided. |
| 524 strategies passed all six filters | same, `:296` | as above, before the >10y restriction | `VALIDATION_REORDER_2026-08-03.md:19` cites 524 without the restriction and without distinguishing it from 478. Corrected here. |
| Build order: naked signal → risk/sizing → uncorrelated combination → regime gating on top | same, `:20` (as summarised in `VALIDATION_REORDER_2026-08-03.md`) | methodological claim, not an empirical result | Adopted as Athena doctrine. Athena currently violates it — regime is entangled inside the signal (`VALIDATION_REORDER_2026-08-03.md:52`). |

---

## Open questions with no study yet

Carried from `VALIDATION_REORDER_2026-08-03.md` so they stay visible.

| Question | Why it matters | Blocked on |
|---|---|---|
| Does VIX-MR survive with the signal run **naked** (regime pinned, seeding off, overrides off)? | The 2026-08-03 FAIL was on a configuration where regime is entangled in the band width, so it did not test the signal itself. | Nothing — this is the highest-value open study. |
| Do results hold with **real quote-based fills** instead of Black-Scholes model-mid? | Every backtest result to date assumes model-mid fills. Reality is worse, so all current numbers are optimistic. | Quote archive. |
| Is the archive long enough to fold meaningfully? | 128 days of 1-min history yields few short folds. | Bar archiver (not built). |
| Are the learners' proposals any good out-of-sample? | They currently tune on the tape just traded. | Attribution loop (not built). |

---

*Registry created 2026-08-07 under `PROTOCOL.md`. Append rows; do not rewrite history.*
