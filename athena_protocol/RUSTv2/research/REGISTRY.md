# Athena Study Registry

The index of every study run under `PROTOCOL.md`. Its purpose is that a question,
once answered, is never re-derived from scratch — the documented failure mode in
`ATHENA_RETROSPECTIVE_2026-07-21.md`.

---

## Studies

| ID | Question | Pre-registered rule | Verdict | Date | Artifacts |
|---|---|---|---|---|---|
| **S001** | Does the spread-capture shadow journal produce the evidence its own go/no-go gate requires? | ≥30 paired fill observations, RTH, current gate stack, median round-trip capture ≥0.25 of quoted spread net of fees | **NOT MEASURABLE** | 2026-08-07 | [`studies/S001-spread-capture-gate/`](studies/S001-spread-capture-gate/) |
| **S002** | Does the universe published by `sector_flow_scanner.py` cause `antigravity_scanner.py` to propose measurably better setups than the hardcoded `TECH_UNIVERSE_FALLBACK`? | ≥60 paired proposal-days (≥30/arm), RTH, frozen config, dynamic arm's median realised forward edge exceeding fallback by **≥0.15 pp net of modelled round-trip cost**, sign stable across a 1,000-draw block bootstrap at 90% | **PART A RUN** (exploratory diagnostic, 2026-08-13) — confirmatory rule **not adjudicated**; instrument cannot currently produce the sample, see [`BLOCKER-gates.md`](studies/S002-sector-universe-gates/BLOCKER-gates.md) | 2026-08-13 | [`studies/S002-sector-universe-gates/`](studies/S002-sector-universe-gates/) |
| **S003** | Run naked — regime pinned, seeding off, overrides off — does the VIX-MR signal produce a non-negative OOS Sharpe on the same 128-day archive and same 5 folds that returned −1.37 for the 216-combo sweep? | Exactly one configuration; both **(i) pooled OOS daily Sharpe ≥ 0.0** and **(ii) pooled OOS net expectancy ≥ 0 under 1-tick slippage**. Kill if Sharpe ≤ −1.0 *and* expectancy negative. | **KILL** — pooled OOS Sharpe **−11.605**, net expectancy **−$11.27/trade** under 1-tick slippage; both kill conditions met. Signal is negative **in sample** in all 4 folds (IS Sharpe −11.8 / −15.8 / −14.3 / −14.2 on 400+ fitted trades each), so the 2026-08-03 IS +1.96 was manufactured by selection, not degraded by it. Reading B. VIX-MR book retired; standing kill condition fired. Archive had shrunk 9 trading days since 2026-08-03, so the pre-registered 5-fold comparison could not be run — see REPORT threat 5 | 2026-08-30 | [`studies/S003-naked-signal-baseline/`](studies/S003-naked-signal-baseline/) |
| **S004** | Using only prior-close information, does a Chaikin Money Flow signal on the QQQ/TQQQ pair classify the following TQQQ session as trend or mean-reversion above its base rate? | ≥500 admissible OOS days, TREND rate in the top quintile of `D` exceeding the unconditional base rate by **≥10 pp**, 95% stationary-block-bootstrap CI excluding zero | **BLOCKED** — TQQQ resolves to *denied* under `account_permissions.json`; see [`BLOCKER-permissions.md`](studies/S004-tqqq-cmf-regime/BLOCKER-permissions.md) | 2026-08-24 | [`studies/S004-tqqq-cmf-regime/`](studies/S004-tqqq-cmf-regime/) |
| **S005** | *(reserved)* Building and journalling a two-playbook TQQQ book, journal-only, no order code. | — | **RESERVED, not written** — the ID is claimed by `S004`'s outcome table and threat 8, which route a S004 PASS to S005 and require it to pre-register a naked-playbook baseline. Do not reuse. | reserved 2026-08-24 | referenced from [`studies/S004-tqqq-cmf-regime/`](studies/S004-tqqq-cmf-regime/) |
| **S006** | Does a regime forecast built only from the Asian/European sessions and the US pre-market predict the US session's character better than assuming today resembles yesterday? | ≥60 scoreable full sessions, zero point-in-time violations, composite beats persistence on **McNemar exact p < 0.05 (one-sided)** **and** Brier strictly below persistence. Void rate >10% ⇒ NOT MEASURABLE regardless of accuracy. | **PRE-REGISTERED** — forward scoring not yet started | 2026-08-29 | [`studies/S006-session-handoff/`](studies/S006-session-handoff/) |
| **S008** | On days where energy-sector volume is anomalous AND oil proxy (USO) spikes ≥1.5% AND VIX spikes ≥8% within 15 min (geopolitical-catalyst proxy), does VIX revert to pre-spike within 60 min at ≥70% rate and ≥10pp above unconditional baseline? | ≥30 catalyst events in holdout; gated rate ≥70% AND ≥10pp above unconditional. KILL if gated rate < baseline. NOT MEASURABLE if <30 events. 1 configuration, no tuning. | **BLOCKED** — requires Polygon.io intraday API (not yet integrated) | 2026-09-06 | [`studies/S008-geopolitical-vix-reversion/`](studies/S008-geopolitical-vix-reversion/) |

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
| 2026-08-13 | S002 | 0 evaluated — Part A audit of one fixed configuration, like S001 · **2 committed** for the unrun Part B | 21 scanner-day records | `studies/S002-sector-universe-gates/` |
| 2026-08-30 | S003 | **1 evaluated** — naked baseline, single configuration, no selection step | 4 folds over a 79-trading-day stitched archive | `studies/S003-naked-signal-baseline/` |
| 2026-08-24 | S004 | 0 evaluated — blocked before execution · **3 committed** (1 confirmatory + 2 exploratory) | — | `studies/S004-tqqq-cmf-regime/` |
| 2026-08-29 | S006 | 0 evaluated — forward scoring not started · **1 committed** | forward-only; no back-scoring | `studies/S006-session-handoff/` |

**Running total: ~106,101 configurations evaluated**, excluding recurring sweeps
whose lifetime count is not tracked (a gap: the nightly 108-combo sweep has run
nightly since June and its true total is likely in the tens of thousands).

**Evaluated vs committed — read this before correcting anything.** This ledger
counts configurations that have actually touched the data, which is what a
realised selection effect is made of. Pre-registered-but-unrun studies commit
trials they have not yet spent: **6 committed and unevaluated** across S002 (2),
S004 (3) and S006 (1) — S003's single trial was evaluated 2026-08-30 and has
moved into the table above. A study must add *its own* committed N to the
running total when it computes a selection statistic — which is exactly what
each of those PREREGs already specifies (S002 uses 106,102, S003 106,101, S004
106,103, S006 106,101). Do not double-count: a study's trials enter this table
only once they have been evaluated, and at that point its own correction figure
becomes the new base.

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
| ~~Does VIX-MR survive with the signal run **naked**?~~ **ANSWERED 2026-08-30 by S003: no.** Negative in sample in every fold. | — | Closed. Do not re-derive. |
| Do results hold with **real quote-based fills** instead of Black-Scholes model-mid? | Every backtest result to date assumes model-mid fills. Reality is worse, so all current numbers are optimistic. | Quote archive. |
| Is the archive long enough to fold meaningfully? | 128 days of 1-min history yields few short folds. | Bar archiver (not built). |
| Are the learners' proposals any good out-of-sample? | They currently tune on the tape just traded. | Attribution loop (not built). |

---

*Registry created 2026-08-07 under `PROTOCOL.md`. Append rows; do not rewrite history.*
