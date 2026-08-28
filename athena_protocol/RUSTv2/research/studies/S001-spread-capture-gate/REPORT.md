# S001 — Is the spread-capture gate measurable?

> **VERDICT: NOT MEASURABLE.** After 22 days of shadow journalling, the metric the
> book's entire go/no-go decision rests on — `fill_vs_spread` — has been recorded
> **zero times**, and cannot be produced by the current pipeline at all. Of the
> 144 candidates on record, **none is admissible**: 46.5% were captured with the
> options market closed, and 100% predate the gate stack now in force. This is a
> finding about the apparatus, not about the edge. The edge remains untested.

**Date:** 2026-08-07 · **Pre-registration:** [`PREREG.md`](PREREG.md) ·
**Artifacts:** [`results.json`](results.json), [`data_manifest.json`](data_manifest.json)

> **Standing of the evidence.** Part A (§3–§6) is **exploratory and
> retrospective** — an audit of what the apparatus has recorded, not a hypothesis
> test. Part B, the confirmatory fill-measurement experiment, is pre-registered
> and **has not been run**, because §5 shows it cannot yet be.

---

## 1. Question and pre-registered rule

Does the spread-capture shadow journal produce the evidence its own go/no-go gate
requires — and if not, what instrument would?

The rule, quoted verbatim from [`PREREG.md`](PREREG.md):

> The spread-capture book advances past journal-only **only if ≥ 30 independent
> paired fill observations**, captured during RTH under the post-2026-08-03 gate
> stack, show a **median round-trip capture ≥ 0.25 of the quoted spread**, net of
> fees.

This restates the operator's own doctrine of 2026-08-03: spread capture is the
first-priority book *only* when fills land on our side of the book — otherwise,
"nevermind."

## 2. Population and availability

**Universe:** TQQQ and QLD options, Public.com only. Both underlyings predate the
window comfortably (TQQQ 2010-02, QLD 2006-06); the shadow journal begins
2026-07-16.

**External evidence does not reach this book.** The AI-Pathways result — mean
reversion is the only family with positive average out-of-sample Sharpe, 304 of
478 survivors — is real and well-founded, but it was established on a universe
that cannot speak to this question, for two independent reasons:

1. **Instrument availability.** The 478 figure is the 524 six-filter survivors
   *restricted to assets with more than 10 years of history*
   (`School/_video_nLQhKkjkuWI_transcript.txt:296-306`); the source names XLC,
   launched mid-2018, as an asset the filter removes. Newer instruments — and the
   more recent options liquidity on the leveraged-ETF complex — are outside that
   population by construction.
2. **Mechanism.** It validated *directional, daily-bar* strategies. Spread capture
   is an *execution* edge: it profits from the quoted spread, not from direction.
   Nothing in a daily-bar directional result speaks to whether a resting limit
   gets filled at the bid.

The module header already has the logic right — capture must ride on top of a
directional edge that survived validation. The point here is narrower and
sharper: **that external validation licenses the directional layer, for
instruments in its universe, and this book is outside it on both counts. There is
no external prior to lean on. Local measurement is the only evidence available** —
which is exactly why the instrument matters so much.

## 3. Data and provenance

| Input | Bytes | SHA-256 (leading 16) |
|---|---:|---|
| `spread_capture_journal.jsonl` | 85,795 | `f12be86895088065` |
| `spread_capture_baseline.json` | 26,515 | `912e72650bc5df5d` |
| `brain/spread_capture_book.py` | 39,955 | `3a8f104f8fd6dfbc` |
| `research/studies/S001-…/analyze.py` | 16,444 | `fb03c7ae2739ca86` |
| `_spread_capture_snapshots/` | 18 files | individually hashed in the manifest |

Window **2026-07-17 → 2026-08-07** (22 calendar days, 16 trading days).
162 journal records, **0 unparseable**: 18 `scan` lines, 144 `candidate` lines,
**0 `fill` lines**.

### Qualification — what is admissible

Applying the three criteria fixed in `PREREG.md` *before* any result was examined:

| Criterion | In | Excluded | Admissible |
|---|---:|---:|---:|
| Session validity (RTH 09:30–16:00 ET) | 18 scans | 12 (10 off-hours, 2 weekend) | **6** |
| Gate-stack currency (carries MR gate fields) | 144 candidates | 144 | **0** |
| Metric presence (`fill_vs_spread`) | 162 records | 162 | **0** |

**The admissible corpus for the pre-registered rule is empty.** Everything below
explains why, and what it would take to change that.

## 4. Method

The audit reuses the live module's own definitions rather than reimplementing
them, so it cannot drift from the code it audits: `fill_metrics()`
(`brain/spread_capture_book.py:369`) and `_parse_ts()` (`:267`). Session
classification uses `zoneinfo` against America/New_York. Every input is hashed
with SHA-256. The script is read-only — it never writes outside its own study
directory, never touches the journal or baselines, and contains no order logic.

## 5. Results

### 5.1 The gate metric has never been recorded — not once

`fill_vs_spread` is computed in exactly one place, `fill_metrics()`
(`brain/spread_capture_book.py:369`), which is reachable from exactly one caller,
`build_fill_line()` (`:611`), which is reachable from exactly one entry point:
the **manual** `--log-fill` CLI flag (`:96`).

The scheduled `spread-capture-chain-feed` task fetches chains and runs the
scanner. The scanner writes `scan` and `candidate` lines. **It has no code path
that can emit a `fill` line.**

| | |
|---|---:|
| `fill`-kind journal lines | **0** |
| records containing `fill_vs_spread` | **0** |
| **gate measurable** | **False** |

This is the finding. The book has been journalling faithfully for three weeks and
the journal is structurally incapable of producing the one number the decision
depends on. The instrument does not measure the quantity of interest.

### 5.2 Two-thirds of the corpus was captured with the market closed

| Session | Scans | Share |
|---|---:|---:|
| RTH (09:30–16:00 ET) | 6 | **33.3%** |
| Off-hours | 10 | 55.6% |
| Weekend | 2 | 11.1% |

The scheduled task is registered for 09:45/12:45/15:45 ET on weekdays. Only 5 of
18 scans land anywhere near that. The rest run at 00:11, 00:42, 00:45, 02:11,
02:13(→22:13 prev), 03:19, 06:11, 06:43, 07:36, 20:03 ET — plus one on Saturday
2026-07-25 and one on Sunday 2026-08-02.

This matters twice. First, quotes captured outside RTH are stale or artificially
wide, so **the rolling spread baselines that gate 3 compares against are being
built from untradeable quotes** — the gate is calibrated on a fiction. Second:

> **67 of the 144 candidates (46.5%) come from a single scan at 00:45 ET on
> 2026-07-30 — the options market was closed.** Those candidates could not have
> been traded at those prices by anyone.

Full per-scan detail:

| ts (UTC) | ET | Day | Session | Cands | VIX |
|---|---|---|---|---:|---:|
| 2026-07-17T07:19 | 2026-07-17 03:19 | Fri | OFF_HOURS | 0 | 17.97 |
| 2026-07-22T11:36 | 2026-07-22 07:36 | Wed | OFF_HOURS | 0 | 17.42 |
| 2026-07-22T15:07 | 2026-07-22 11:07 | Wed | **RTH** | 0 | 16.94 |
| 2026-07-25T10:43 | 2026-07-25 06:43 | Sat | WEEKEND | 0 | 18.58 |
| 2026-07-30T04:42 | 2026-07-30 00:42 | Thu | OFF_HOURS | 0 | 20.66 |
| 2026-07-30T04:45 | 2026-07-30 00:45 | Thu | OFF_HOURS | **67** | 19.86 |
| 2026-07-31T00:03 | 2026-07-30 20:03 | Thu | OFF_HOURS | 0 | 17.09 |
| 2026-07-31T13:53 | 2026-07-31 09:53 | Fri | **RTH** | **77** | 17.75 |
| 2026-07-31T16:53 | 2026-07-31 12:53 | Fri | **RTH** | 0 | 16.83 |
| 2026-08-02T16:53 | 2026-08-02 12:53 | Sun | WEEKEND | 0 | 15.99 |
| 2026-08-03T13:55 | 2026-08-03 09:55 | Mon | **RTH** | 0 | 16.18 |
| 2026-08-04T06:11 | 2026-08-04 02:11 | Tue | OFF_HOURS | 0 | 15.86 |
| 2026-08-05T02:13 | 2026-08-04 22:13 | Tue | OFF_HOURS | 0 | 16.50 |
| 2026-08-05T04:11 | 2026-08-05 00:11 | Wed | OFF_HOURS | 0 | 16.50 |
| 2026-08-05T13:53 | 2026-08-05 09:53 | Wed | **RTH** | 0 | 15.94 |
| 2026-08-06T10:11 | 2026-08-06 06:11 | Thu | OFF_HOURS | 0 | 15.15 |
| 2026-08-07T02:09 | 2026-08-06 22:09 | Thu | OFF_HOURS | 0 | 15.15 |
| 2026-08-07T13:53 | 2026-08-07 09:53 | Fri | **RTH** | 0 | 14.90 |

### 5.3 The entire candidate corpus predates the current gate stack

The MR base-signal gate (gate 1, `MR_Z_ENTRY`) requires the underlying to be
stretched before any contract can qualify, and tags each candidate with its
z-score source. It was added 2026-08-03 and its header cites
`VALIDATION_REORDER_2026-08-03.md`.

| | |
|---|---:|
| candidates before 2026-08-03 | **144** (100%) |
| candidates carrying MR gate fields | **0** |
| **admissible candidates** | **0** |

Every candidate on record was generated by a configuration that no longer exists.
They are not weak evidence about the current book — they are evidence about a
different one.

### 5.4 Under the current gate stack, the book has produced nothing

| Since 2026-08-03 | |
|---|---:|
| scans | 8 |
| candidates | **0** |

Across eight scans and five sessions, as VIX drifted 16.18 → 14.90, the book
found nothing. This is not necessarily a fault: gate 2 requires an IV regime, and
in a VIX-15 tape it should stay silent. But it means the corrected configuration
has **never once produced a candidate**, so there is no evidence about it in
either direction.

A contributing mechanism: `iv_rank` is `null` in every record. The IV-rank arm of
gate 2 needs 10 observations per underlying to arm and has not reached it, so
only the VIX-percentile arm has ever fired — and that arm fires only in elevated
vol. The book is effectively running on one of its two intended triggers.

### 5.5 The instrument cannot reach the pre-registered sample

Two independent shortfalls, and both must be closed.

**Cadence.** Whether a limit resting at the bid would have filled within a
30-minute horizon cannot be determined from snapshots taken hours apart. Resolving
it requires quotes at ≤15-minute spacing — about 26 observations per RTH day.

| | |
|---|---:|
| observed RTH observations per RTH day | **1.2** |
| required | **26** |
| **shortfall** | **21.7×** |

**Yield.** Candidates appeared on 2 of 16 trading days (12.5%), and only 1 of 6
RTH scans (16.7%) produced any — and that one was under the superseded gate
stack. Under the current stack the RTH yield is **0 of 3**.

Time to 30 independent observations, *assuming the 21.7× cadence gap is closed
and the pre-2026-08-03 candidate rate returns*:

| Independence assumption | Candidate-days needed | Trading days | Elapsed |
|---|---:|---:|---|
| Session-level (conservative — observations within one session share regime, underlying and moment) | 30 | ~240 | **~11–12 months** |
| Snapshot-level (optimistic — the `PREREG.md` floor: one per underlying per snapshot) | ~7 | ~56 | **~2.5–3 months** |

Both figures are generous: they assume elevated-vol days recur at the observed
12.5% rate, and they credit the more permissive superseded gate stack. Under the
current stack, with an observed yield of zero, **no completion date can be
estimated at all.**

## 6. Robustness

The findings are counts of records and code paths, not estimates, so conventional
stress testing does not apply. The three that could move were checked:

- **Session classification** — validated by `--self-test` against four hand-worked
  cases spanning RTH, off-hours, a weekend and the 16:00 ET boundary. US market
  holidays are not modelled; the window contains none, and any miss would
  *over*-count RTH, which runs against this report's own conclusion.
- **Gate-stack detection** — tested to split correctly on a synthetic pair
  straddling the epoch. It looks for any of four MR field names, so it errs
  toward *admitting* candidates. It still found zero.
- **The zero-fill finding** — confirmed two independent ways: by scanning all 162
  records for the key, and by tracing the call graph from `fill_metrics()` back to
  its only entry point. A synthetic record carrying the metric is correctly
  detected, so the check is not silently broken.

## 7. Threats to validity

**Where this report could be wrong in its own favour:**

- Off-hours snapshots are ruled inadmissible on timestamp, not on quote
  inspection. Some may have carried genuinely live quotes. The conservative choice
  was deliberate but it does inflate the exclusion count.
- The 21.7× cadence figure follows from a 30-minute adjudication horizon, which is
  a judgement, not a measurement. A shorter intended holding period would demand
  an even higher cadence; a much longer one would demand less.

**Where it could be wrong against itself:**

- Quote-based fill adjudication is an *inference*, never an observation. Queue
  position is not in the data, so even a perfectly instrumented version of this
  experiment yields an **upper bound** on fill probability. The real book will do
  worse than whatever Part B measures.
- The 12.5% candidate-day rate comes from 2 events. That is far too small a base
  for a reliable projection; the true rate could be materially higher or lower,
  and both duration estimates should be read as order-of-magnitude only.

## 8. Adjudication

The pre-registered rule requires ≥30 independent paired fill observations, RTH,
under the post-2026-08-03 gate stack. The admissible count is **0**, and §5.5
shows the current pipeline cannot generate them.

The rule is not met, and it is not met **because the apparatus cannot produce the
measurement** — not because the measurement came back unfavourable.

> **VERDICT: NOT MEASURABLE.**

## 9. What this does and does not license

**It does not license any conclusion about spread capture as an edge.** Nothing
here says fills do or do not land on our side of the book. That question is
exactly as open as it was on 2026-07-16. Anyone citing this report as evidence
against the strategy has misread it.

**It does license these statements:**

- The 22 days of shadow journalling produced **no evidence bearing on the gate**,
  and would not have produced any had it continued unchanged for a year.
- The 144 candidates should not be cited as evidence about the current book. Half
  came from a closed market; all came from a retired configuration.
- The spread baselines in `spread_capture_baseline.json` are contaminated by
  off-hours quotes and should be rebuilt from RTH data before gate 3 is trusted.
- The operator's "nevermind" condition has **not** been triggered — it was never
  reached. Invoking it now would retire the book on an absence of measurement
  rather than on a measurement.

## 10. What changes as a result

1. **The book stays journal-only.** Unchanged, but now for a documented reason.
2. **A decision is owed, and it is the operator's, not the researcher's:** build
   the instrument §5.5 specifies, or invoke "nevermind" and close the book. The
   honest framing is that this book has consumed three weeks of journalling and
   produced zero decision-relevant data — so the question is whether an estimated
   3–12 months of instrumented collection is worth it, against the alternative of
   spending that effort on the naked-signal VIX-MR study, which is unblocked
   today.
3. **`spread_capture_baseline.json` is suspect** and should be rebuilt RTH-only
   before gate 3 is relied on. Not done here — it mutates a live artifact.
4. **The snapshot feed's scheduling is broken** — 13 of 18 runs fired outside
   their registered window. Worth diagnosing regardless of the outcome above,
   since any future instrument inherits it.
5. **No live behaviour changed.** No file under `RUSTv2/brain/` was modified, no
   journal was written, no broker was contacted.

## 11. Reproduction

```bash
python research/studies/S001-spread-capture-gate/analyze.py --self-test
```

```bash
python research/studies/S001-spread-capture-gate/analyze.py
```

Deterministic — no sampling, no seed. Re-running reproduces every figure above
and rewrites `results.json` and `data_manifest.json`; only `generated_utc`
changes. Code pinned at SHA-256 `fb03c7ae2739ca86…`; the module under audit at
`3a8f104f8fd6dfbc…`. If either hash differs from the manifest, the numbers in
this report no longer describe the code on disk.
