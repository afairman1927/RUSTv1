# S0NN — Pre-registration: <short title>

**Written:** <YYYY-MM-DD>
**Status:** written before results were examined · **not to be edited after**

> Editing this file after seeing results converts a test into a search. If the
> rule turns out to be wrong, open a new study and record in `REGISTRY.md` that
> it was motivated by this one's outcome.

---

## Question

One sentence. A question with a determinate answer, not a topic.

## Why it matters

What decision hangs on the answer. If nothing does, this is not a study.

## Hypothesis

The specific, falsifiable claim under test. State the direction.

## Population and availability window

- **Universe:** every instrument, named.
- **Availability:** the date each instrument (and the data for it) became
  available, and whether that window covers the test period.
- **External evidence relied upon:** the claim, its source, and whether it was
  established on a population that contains this one. If not, say what that
  costs the inference. See `PROTOCOL.md` Rule 2.

## Data

Which files, which date range, and the admissibility criteria — what will be
excluded at the Qualify stage and why (session hours, staleness, superseded
configuration, missing fields). Decided now, before results.

## Method

The procedure, in enough detail that someone else would run the same test.
Name the existing functions being reused.

## Decision rule — BINDING

State the sample size, the statistic, and the threshold, in one testable sentence:

> The <thing> advances only if **≥ N** <observations>, <admissibility
> conditions>, show <statistic> **≥ / ≤ X**.

**Kill threshold:** what result retires this approach rather than merely failing it.

**If the sample is not reached:** the verdict is `INCONCLUSIVE` or
`NOT MEASURABLE` — never an extension of the window to chase significance.

## Trials

Configurations this study will evaluate: **N**. Cumulative total from
`REGISTRY.md` before this study: **M**. Any selection statistic uses M + N.

## What each outcome licenses

| Outcome | What follows |
|---|---|
| PASS | ... (usually the next stage, rarely live capital) |
| FAIL | ... |
| KILL | ... |
| NOT MEASURABLE / INCONCLUSIVE | ... |

## Threats to validity anticipated in advance

Listing them now is what stops them becoming post-hoc excuses later.
