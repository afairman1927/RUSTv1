# Athena Research Protocol

**Status:** binding for all research work in this repository, from 2026-08-07.
**Applies to:** every claim about whether an edge exists, how large it is, or
whether something should be promoted toward live capital.

---

## Why this exists

Athena's failure mode is documented in its own history, not imported from
theory. `ATHENA_RETROSPECTIVE_2026-07-21.md` found that the equity-book verdict
was written on 2026-07-09 and independently re-derived on 2026-07-21 with new
tooling — same answer, twelve days apart — and that the response to an
unresolved edge question had repeatedly been to build another brain or another
validator rather than to close the question. Its prescription was: *pre-register
a single test with a kill threshold, fix the sample in advance, and stop
re-slicing.*

This protocol is that prescription made procedural. It is deliberately small.
Four markdown files and a per-study folder — no framework, no runtime, nothing
that itself needs maintaining. **If following this protocol ever costs more
effort than the study it governs, the protocol is wrong and should be cut down.**

---

## The pipeline

Modelled on the AVOBMAT iterative corpus workflow. The ordering is the point:
provenance before cleaning, cleaning before configuration, configuration before
testing, testing before selection. Skipping upstream stages is what produces
results that cannot be trusted or reproduced.

| # | Stage | What it means here | Required artifact |
|---|-------|--------------------|-------------------|
| 1 | **Ingest** | Declare the corpus. Every input file named, counted, hashed. | `data_manifest.json` — path, bytes, SHA-256, row count, date range |
| 2 | **Qualify** | Data hygiene *gate*, not a footnote. Session-hours validity, staleness, gaps, records produced under a superseded configuration. Inadmissible data is excluded here, before anyone looks at a result. | QC section in `REPORT.md`, with counts excluded and why |
| 3 | **Pre-register** | Hypothesis, sample size, decision rule, kill threshold — written **before** results are seen. | `PREREG.md`, timestamped, never edited after results |
| 4 | **Execute** | One command reproduces the whole study. | exact command + code SHA-256/commit + seed in `REPORT.md` |
| 5 | **Adjudicate** | Apply the pre-registered rule mechanically. No post-hoc threshold revision, no "but if we exclude…". | verdict line, quoting the rule from `PREREG.md` |
| 6 | **Interpret** | What the result does and does not license. Threats to validity are mandatory, not optional. | Threats-to-validity section |
| 7 | **Export** | Publish and register so the answer is never re-derived from scratch. | `REPORT.md`, `report.html`, one row in `REGISTRY.md` |

---

## The three binding rules

### Rule 1 — Pre-registration is binding

The hypothesis, the sample size, the decision rule and the kill threshold are
fixed in `PREREG.md` before results are examined. If the rule is not met, the
verdict is the kill. A failed study is a completed study.

Changing a threshold after seeing results converts a test into a search. If a
rule genuinely was wrong, that is a *new* study with a new ID, and the registry
records both — including that the second was motivated by the first's failure.

**Exploratory work is legitimate and must be labelled.** A study may contain a
retrospective/exploratory section; it may not present exploratory findings as
though they were confirmatory. Where a study is exploratory throughout, say so
in the first line, and let its pre-registration govern the *forward* test it
proposes.

### Rule 2 — State the population and the availability window

Every study names its universe, the availability window of each instrument in
it, and — when leaning on external evidence — whether that evidence was
established on a population that actually contains this one.

This rule exists because of a real, specific trap. The AI-Pathways result that
motivates Athena's whole mean-reversion thesis reports **478 surviving
strategies, 64% of them mean reversion.** That 478 is the 524 six-filter
survivors **restricted to assets with more than 10 years of history**
(`School/_video_nLQhKkjkuWI_transcript.txt:296-306`); the source names XLC,
launched mid-2018, as an asset the filter excludes. The headline is therefore
conditioned on a 30-asset universe that structurally excludes newer instruments —
including much of the leveraged-ETF complex Athena wants to trade, whose options
liquidity is more recent still.

Mean reversion being the winning *family* is well-supported. It is not evidence
that the family transfers to instruments the study could not contain, nor that a
*directional daily-bar* result transfers to an *execution* edge on options.
Citing 478 or 524 without its qualifier is a protocol violation.

### Rule 3 — Count trials cumulatively

The registry maintains a running total of configurations evaluated against
Athena's data, across all studies and all time. Deflated Sharpe, PBO and every
multiple-testing correction are meaningless against a per-study trial count when
the same tape has been searched repeatedly.

Any study reporting a selection statistic must use the cumulative count from
`REGISTRY.md`, not its own local one, and must add its own trials to the ledger
on completion.

---

## Study layout

```
research/
  PROTOCOL.md                  this file
  REGISTRY.md                  index, trial ledger, external-evidence table
  templates/
    PREREG.md
    REPORT.md
  studies/
    S00N-short-slug/
      PREREG.md                stage 3 — written first, never edited after results
      analyze.py               stage 4 — one command, --self-test, read-only
      data_manifest.json       stage 1 — generated, never hand-written
      results.json             stage 4 — machine output the report cites
      REPORT.md                stages 5-7
      report.html              stage 7
```

**Study code is read-only by default.** It reads journals, snapshots and state;
it writes only inside its own study directory. A study that needs to mutate live
state is not a study — it is a change, and goes through the normal path.

---

## Verdict vocabulary

Use exactly one, in the first line of `REPORT.md`:

| Verdict | Meaning |
|---|---|
| **PASS** | Pre-registered rule met. States what this licenses — usually the next stage, not live capital. |
| **FAIL** | Rule not met. The thing does not advance. |
| **KILL** | Rule not met and the approach is retired. Stronger than FAIL; records what would have to change to revisit. |
| **NOT MEASURABLE** | The instrument cannot produce the evidence the rule requires. Distinct from FAIL — says nothing about the underlying edge, everything about the apparatus. |
| **INCONCLUSIVE** | Ran clean, sample insufficient for the rule to discriminate. Must state the sample that *would* suffice. |

`NOT MEASURABLE` and `INCONCLUSIVE` are not failures of the researcher. Recording
them honestly is what stops the same question being re-opened in three weeks.

---

## Promotion gates

No book advances toward live capital without, in order:

1. a **PASS** on a walk-forward study whose OOS record is genuinely out of
   sample (`brain/walk_forward.py`);
2. a **PASS** through the six-filter funnel on the OOS record only
   (`brain/validation_funnel.py`), including the 2× cost stress;
3. a **ROBUST** verdict from the trade reshuffle (`brain/trade_reshuffle.py`) —
   noting that a consistently losing curve also reshuffles ROBUST, so this is a
   necessary and never a sufficient condition;
4. a frozen-parameter forward sample (`ATHENA_FREEZE_PARAMS=1`) meeting the
   minimum trade count from `CURRICULUM.md`.

These gates are currently enforced by this document, not by code. Wiring them
into the watchdog is a known open step
(`VALIDATION_REORDER_2026-08-03.md`, remaining steps).

---

## Reporting style

Reports are written to be read by a competent sceptic who does not already agree.

- **Verdict first**, in the first line. No burying it.
- **Numbers carry provenance** — every figure traceable to `results.json` or a
  cited file and line.
- **Both directions of caveat.** A negative result that overstates its own
  strength is as much a failure as a positive one.
- **Say what the result does not license.** This is the section that prevents the
  next lap of the re-derivation loop.
- No hedging language around findings that are actually solid; no confident
  language around findings that are not.

---

## Amending this protocol

Amendments are dated and appended below, with the reason. The protocol may be
loosened — but not retroactively, and not to accommodate a result.

| Date | Change | Reason |
|---|---|---|
| 2026-08-07 | Created. | Operator directive: professional studies and reports from now on. First applied in S001. |
