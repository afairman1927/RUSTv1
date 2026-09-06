# What four results converge on — 2026-08-13

**Status:** synthesis across completed work. No new study, no new trials, no new
configurations evaluated. Every figure below is traceable to a file and line.

**Purpose:** to close a question that has been re-derived repeatedly. The
documented failure mode (`ATHENA_RETROSPECTIVE_2026-07-21.md`) is that an
unresolved edge question gets answered by building another brain rather than by
recording the answer. This document records the answer. If you find yourself
about to build a fifth thing to ask the same question, read this first.

---

## The one-line finding

**Athena has not yet failed to find an edge. Athena has not yet reached the point
of honestly testing for one.** Three of the four results below were stopped by
the apparatus or by selection effects *upstream* of the edge question. Only one
is a genuine measurement of an edge, and it is narrower than it looks.

That distinction is the whole document. "No edge exists" and "the instrument
never got far enough to ask" feel identical from the operator's chair — both
produce a negative and a sense of circling — but they license opposite next
moves.

---

## The four results

### 1. VIX mean reversion — walk-forward FAIL (2026-08-03)

Source: `VALIDATION_REORDER_2026-08-03.md:112-155`

1,080 walk-forward selections (216 configs × 5 folds) over a 128-day stitched
archive. A fold-boundary contamination bug was found and fixed *before* the
headline run — the engine treated `data_end_date` as inclusive
(`backtest_engine.py:357-359`), putting one full trading day in both the
selection set and the OOS set.

| Metric | Value |
|---|---|
| OOS trades | 187 |
| OOS net (pre-slippage) | −$61.18 |
| OOS daily Sharpe | **−1.37** |
| mean IS Sharpe | **+1.96** |
| win rate / profit factor | 26.2% / 0.79 |
| max drawdown | 1.33% |
| with 1-tick slippage | −$1,902 |

**Verdict: FAIL.** Fails funnel (a) Sharpe, (c) IS→OOS degradation, (e) deflated
Sharpe 0.0 against a benchmark E[max SR] of 0.73 across 1,080 trials, (f)
negative expectancy under slippage. Passes only (b) drawdown and (d) trade
count. 2× cost stress: FAILS_2X. Reshuffle returned ROBUST — but only because
the losses are small and consistent, and a reliably-losing curve has a shallow
drawdown. That is not a positive signal.

**What it licenses.** The VIX-MR configuration space, as currently parameterised
and costed, does not clear an honest walk-forward on 128 days of archive.

**What it does NOT license** — quoting the source document against itself
(`:152-155`), because this is the most over-readable result in the set:

> It does NOT prove the underlying mean-reversion idea is dead — fills are still
> Black-Scholes model-mid (reality is worse), the archive is 4 months not 15
> years, and the signal has never been run naked (regime is still entangled in
> the band width).

The IS +1.96 → OOS −1.37 inversion is a **selection signature, not a death
certificate.** The strategy is not broken; it is *selected*. Corroborating that
read: the winning parameters do not persist across folds — `stop_loss_pct` flips
−0.20/−0.60, `max_vvix` 120/100, `min_entry_premium` 0.10/0.00. That is the
fingerprint of fitting noise, which is a statement about the search, not about
the market.

---

### 2. Spread capture — NOT MEASURABLE (S001, 2026-08-07)

Source: `research/studies/S001-spread-capture-gate/REPORT.md`, `results.json`

After 22 days of shadow journalling, the metric the book's entire go/no-go
decision rests on — `fill_vs_spread` — had been recorded **zero times**, and
cannot be produced by the current pipeline at all.

| Metric | Value |
|---|---|
| journal records | 162 |
| records carrying `fill_vs_spread` | **0** |
| gate measurable | **false** |
| scans | 18 (6 RTH, 10 off-hours, 2 weekend) |
| candidates | 144, of which **46.5% captured with the options market closed** |
| admissible candidates under the current gate stack | **0** |

**Verdict: NOT MEASURABLE.** A finding about the apparatus, not the edge. The
edge remains untested — the instrument does not measure the quantity of
interest (`REPORT.md:122`).

**What it licenses.** Build the instrument specified in `REPORT.md:203` (§5.5),
or invoke "nevermind" and close the book. Nothing else.

**What it does NOT license.** Any claim whatsoever about whether spread capture
works. Zero admissible observations means zero evidence in either direction.

---

### 3. Equity mean-reversion universe — all rejected (2026-08-07)

Source: `universe_selection.jsonl`, run `20260807T051955Z`, 80 records

The most statistically serious thing in the repository. Fit/verify split
(fit 2024-08-04→2026-02-03, verify 2026-02-04→2026-08-06), net-of-cost excess
returns against a sector benchmark, Benjamini–Hochberg FDR control at q=0.10
across 77 hypotheses.

| Outcome | Count |
|---|---|
| REJECTED | **80 / 80** |
| `FAILED_FDR` | 77 |
| `NO_DATA` | 3 |
| survives BH | **0** |
| survives BY | **0** |
| verify-positive | **0** |

**Verdict: a genuine negative.** This is the only one of the four that actually
measured an edge and found none. Not one of 77 midcap names showed net-of-cost
mean reversion surviving multiple-testing correction, and not one was
verify-positive out of sample.

**What it licenses.** Scepticism toward the affordable-equity mean-reversion
premise as currently specified — which is book priority #3
(`CLAUDE.md`, "Cheap IBKR equity mean reversion, gated by net-of-cost
tradeable"). The gate did its job: net-of-cost, it isn't tradeable.

**What it does NOT license.** It is **one run, on one date, on one curated
midcap list, at one horizon.** It has never been repeated. The curated list was
assembled 2026-07-13 without per-name thesis (`rationale` field, run
`20260807T051955Z`). It is strong evidence, not a closed question — and it is
currently wired to nothing and consumed by nothing.

---

### 4. Sector flow — cannot populate (2026-07-10 → 2026-08-12)

Source: `research/studies/S002-sector-universe-gates/results.json`

| Metric | Value |
|---|---|
| admissible gate failures since wire-up | **16** |
| by gate | `GATE_UNIVERSE` 10, `GATE_TURNOVER` 6 |
| trailing streak | **6 consecutive** `GATE_UNIVERSE` |
| universe sizes produced | 0 (×1), 1 (×5), 2 (×4) — **never ≥3** |
| `_dynamic_universe.json` staleness | **208 h** against a 6 h consumption cap |

**Verdict: apparatus, not edge.** From ~30 candidate tickers across the top 3
sectors, the price-band and volume filters have never once produced the 3 names
the gate requires. `antigravity_scanner.py` has silently run
`TECH_UNIVERSE_FALLBACK` throughout.

**What it licenses.** Nothing about sector rotation. The layer has never
published often enough to be evaluated.

**What it does NOT license.** Loosening the thresholds. See `S002/PREREG.md`
for why that converts a test into a search.

---

## What actually converges

**The honest convergent claim:** in four attempts across three books, the
pipeline has terminated *before* producing an admissible test of an edge in
three cases, and produced a genuine negative in one.

| # | Stopped by | Edge actually tested? |
|---|---|---|
| 1 | selection / overfitting, model-mid fills, 4-month archive | **No** — signal never run naked |
| 2 | instrument does not record the metric | **No** — zero admissible observations |
| 3 | — | **Yes** — 77 hypotheses, FDR-controlled, all rejected |
| 4 | filter stack cannot populate the universe | **No** — layer never published |

**This is why it feels like circling.** The loop terminates upstream, the
termination reads as a failure, and the response each time has been to build the
next module — antigravity in July, sector flow in July, the forecaster in July,
universe selection in August. Four modules, three unanswered questions. The
retrospective predicted exactly this pattern a month before it repeated.

**What does NOT converge, and must not be claimed.** These four are *not*
independent. They share one tape, one cost model, one operator, one set of
assumptions about fills. Reading them as four independent confirmations would
overstate the evidence — and `PROTOCOL.md` is explicit that a negative result
overstating its own strength is as much a failure as a positive one. Result 3 is
the only one that carries real inferential weight, and it carries it alone.

---

## What would have to be true to revisit

Written as falsifiable conditions so that "should we look at this again?" has a
determinate answer instead of a mood.

| Book | Revisit only when |
|---|---|
| **VIX-MR** | The naked-signal baseline runs (regime pinned, seeding off, overrides off) **and** fills come from archived quotes rather than Black-Scholes model-mid. Either alone is insufficient — the 2026-08-03 FAIL cannot distinguish a bad signal from a bad fill model. |
| **Spread capture** | `fill_vs_spread` is recorded on ≥30 RTH round trips under the current gate stack, per the S001 §5.5 instrument. Until then the book stays journal-only and no order code is written (`CLAUDE.md`). |
| **Equity MR** | The `20260807T051955Z` run is repeated on ≥2 further dates with a non-curated, point-in-time-correct universe. If all three come back all-reject, treat the premise as closed rather than re-listing names. |
| **Sector flow** | S002 adjudicates PASS. If FAIL or KILL, remove Step 5 and the cast-table row rather than tuning thresholds. |

**Standing kill condition, pre-committed here:** if the naked-signal VIX-MR
baseline also fails an honest walk-forward with quote-based fills, that is three
books and the shared premise underneath them. At that point the correct action
is to stop adding strategies and say so in `REGISTRY.md` — not to open a fifth
line.

---

## What not to do next

Recorded because each of these is a move the history shows is tempting:

1. **Do not loosen a gate to make a pipeline emit.** Gates refusing to publish
   is the system working. `S002/PREREG.md` covers this.
2. **Do not run another parameter sweep on VIX-MR.** The cumulative ledger is
   already ~106,100 configurations against largely the same tape
   (`REGISTRY.md`). Another grid makes every deflated-Sharpe benchmark worse for
   every future study, permanently.
3. **Do not build a fifth module to answer questions one through four.** That is
   the documented failure mode, verbatim.
4. **Do not cite the AI-Pathways 478 / 524 figures in support of any of this.**
   Rule 2, and both S001 and S002 restate why.

---

## What this is actually evidence of

One thing genuinely converges across all four, and it is not about markets.

In every case the system refused to produce a favourable-looking answer it could
not justify. The sector scanner refused to write a universe it could not
populate. The FDR correction rejected all 80 names rather than reporting the
best-looking few. S001 returned NOT MEASURABLE rather than analysing 144
inadmissible candidates, 46.5% of which were captured with the market closed.
The walk-forward caught its own fold-boundary leak and fixed it before
reporting, then reported a FAIL on the corrected run.

Four opportunities to fool the operator, four refusals. That is the part of this
project that is working, and it is rarer than an edge.

---

*Appended to `research/`. Not a study — no `PREREG.md`, no trials, no registry
row required. Update it when one of the revisit conditions above is met, and
record the date. Do not rewrite the results above; append.*

---

# APPENDED 2026-08-30 — the standing kill condition has fired

Recorded per this document's own closing instruction ("Update it when one of the
revisit conditions above is met, and record the date. Do not rewrite the results
above; append.").

**S003 ran. Verdict KILL.** Pooled OOS Sharpe **−11.605**; net expectancy
**−$11.27/trade** under 1-tick slippage. Both binding kill conditions met.
Full record: `studies/S003-naked-signal-baseline/REPORT.md`.

**The one-line finding above is now out of date, and this is how.** It said:
*"Athena has not yet failed to find an edge. Athena has not yet reached the point
of honestly testing for one."* Result 1 was classified as **not** a test of the
edge — stopped upstream by selection. That classification was correct at the
time and is now superseded. S003 removed the selection and tested the signal
directly.

**It did not fail out of sample. It failed in sample.** Naked IS Sharpe by fold:
−11.808, −15.783, −14.336, −14.174, on 431 / 407 / 457 / 409 fitted trades. A
fixed-width Bollinger fade on VIX loses money on the very data it is fitted to.

This inverts the reading of Result 1. The mean IS **+1.96** was not a real signal
that the search then degraded — it was **produced by the search**, by taking the
best of 216 configurations per fold from a family whose unselected member sits at
−14. Reading A is retired. Reading B holds.

The scoreboard for the four results therefore becomes:

| # | Book | Was | Now |
|---|---|---|---|
| 1 | VIX-MR | stopped by selection — edge untested | **edge tested, none found (S003)** |
| 2 | Spread capture | instrument cannot measure | unchanged |
| 3 | Equity MR | genuine negative, 80/80 rejected | unchanged |
| 4 | Sector flow | layer never published | unchanged |

**Two of four books have now returned genuine negatives**, by different methods,
on different instruments, at different horizons. That is the condition the
standing kill condition was written to detect.

**What it obliges, in this document's own words:** *"stop adding strategies and
say so in `REGISTRY.md` — not to open a fifth line."* Recorded in `REGISTRY.md`
2026-08-30.

**One caveat carried forward honestly.** The kill condition as drafted asked for
an honest walk-forward *with quote-based fills*. S003 still used Black-Scholes
model-mid. That gap does not weaken the verdict — model-mid is the **optimistic**
side of the fill assumption, so quote-based fills can only make this worse. The
fill question no longer gates the VIX-MR decision. It remains open for any future
book.

**A second finding, incidental to S003 but material to everything above.**
`archive_loader` reports **8,123 of 15,611 bars carry proxy VVIX** (VIX × 4.5) and
**7,835 carry proxy VIX3M** (VIX × 1.05). Every run that armed `max_vvix` or
`min_term_structure_slope` — including all 1,080 selections on 2026-08-03 — judged
those two gates against fabricated inputs on roughly half the tape. S003 itself is
unaffected (both gates off by construction), but Result 1's parameter search was
partly searching over synthetic inputs. This does not change the verdict; it
further weakens any residual case for Reading A.

**And the observation this document closed on still holds.** The instrument
refused, again, to produce a favourable answer it could not justify: the archive
check fired and was reported before results were produced, the reshuffle's ROBUST
was reported as meaningless rather than as support, and the one honest objection
to the verdict — a single inherited band-width parameter — is written into the
report rather than left for a reader to find. Five opportunities, five refusals.

*Appended 2026-08-30. Do not rewrite; append.*
