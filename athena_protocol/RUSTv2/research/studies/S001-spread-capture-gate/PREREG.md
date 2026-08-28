# S001 — Pre-registration: spread-capture gate measurability

**Written:** 2026-08-07
**Status:** binding for Part B · **not to be edited after results**

> **Honesty note, required by `PROTOCOL.md` Rule 1.** This study has two parts
> and they do not have the same evidentiary standing.
>
> **Part A is exploratory and retrospective.** The existing journal was inspected
> before any rule was written; no pre-registration was possible, because the data
> already existed and the questions were formed by looking at it. Part A is an
> *audit of the apparatus* — a factual accounting of what has and has not been
> recorded — not a hypothesis test. Its findings are reported as audit facts and
> must not be read as confirmatory evidence about the edge.
>
> **Part B is confirmatory and is pre-registered below**, before any fill data
> exists. Its rule was fixed and approved by the operator on 2026-08-07 prior to
> the collection of a single fill observation.

---

## Question

Does the spread-capture shadow journal produce the evidence its own go/no-go
gate requires — and if not, what instrument would?

## Why it matters

The operator's book-priority doctrine (2026-08-03) makes spread-capture the
**first-priority book**, conditional on one thing: fills must land on our side of
the book. That condition is `fill_vs_spread` (−0.5 = at bid, +0.5 = at ask). The
standing instruction is that until the shadow journal shows it happening in real
quotes, the book stays journal-only — *"otherwise, nevermind."*

So the decision to spend any further effort on this book hangs entirely on
whether that number can be produced. No other question about the book matters
until this one is settled.

## Population and availability window

- **Universe:** TQQQ and QLD options, Public.com account only. IBKR is forbidden
  leveraged ETFs by `account_permissions.json` and this study must not touch it.
- **Availability:** TQQQ listed 2010-02, QLD 2006-06. Both underlyings have >10y
  history; the *shadow journal* for them begins 2026-07-16.
- **External evidence relied upon:** the AI-Pathways result that mean reversion
  is the only family with positive average OOS Sharpe (304 of 478 survivors).
  **It does not support this book.** That result was established on 30 assets
  with >10 years of history, testing *directional daily-bar* strategies. Spread
  capture is an *execution* edge, and the leveraged-ETF options complex is
  outside the population. The module header is already correct that capture must
  ride on top of a validated directional edge — but the external result licenses
  the directional layer only, and only for instruments in its universe. **There
  is no external prior for this book. Local measurement is the only evidence
  available**, which is precisely why the instrument matters.

## Data

- `spread_capture_journal.jsonl` — all records, 2026-07-17 onward.
- `_spread_capture_snapshots/*.json` — raw chain snapshots.
- `spread_capture_baseline.json` — rolling spread/IV/VIX baselines.
- `brain/spread_capture_book.py` — the module under audit.

**Admissibility criteria, fixed before results:**

1. **Session validity.** A quote-derived record is admissible only if captured
   during US equity-options regular hours, 09:30–16:00 ET, on a trading day.
   Off-hours quotes are stale or artificially wide and cannot represent a
   tradeable book.
2. **Gate-stack currency.** A candidate is admissible as evidence about the
   current configuration only if it carries the fields stamped by the gates in
   force. The MR base-signal gate (gate 1) was added 2026-08-03; records without
   `z`/`z_source` predate it and describe a superseded configuration.
3. **Metric presence.** A fill observation requires `fill_vs_spread`. Its absence
   is not a zero — it is an absence of measurement.

## Method

Reuse the module's own definitions rather than reimplementing them, so the audit
cannot drift from the code it audits: `fill_metrics()` (the gate metric,
`brain/spread_capture_book.py:369`) and `_parse_ts()` (`:267`). Session
classification via `zoneinfo` against America/New_York. Provenance by SHA-256
over every input. One command, read-only, `--self-test` offline.

## Decision rule — BINDING (Part B)

> The spread-capture book advances past journal-only **only if ≥ 30 independent
> paired fill observations**, captured during RTH under the post-2026-08-03 gate
> stack, show a **median round-trip capture ≥ 0.25 of the quoted spread**, net of
> fees.

Definitions fixed here so they cannot drift:

- **Paired fill observation** = one entry adjudication and one exit adjudication
  on the same contract; round-trip capture = exit `fill_vs_spread` −
  entry `fill_vs_spread` (1.0 = the full quoted spread realised).
- **Independent** = at most one observation per underlying per snapshot. 77
  candidates drawn from a single chain at a single instant are one observation of
  the book's behaviour, not 77 — they share the underlying, the moment and the
  vol regime. **The effective sample unit is the session, not the contract.**
- **Net of fees** = after Public.com's per-contract commission and exchange fees.

**Kill threshold:** median round-trip capture ≤ 0 across ≥30 independent
observations retires the book. The execution edge would then be measured, absent,
and not worth further instrumentation.

**If the sample is not reached:** the verdict is `INCONCLUSIVE` or
`NOT MEASURABLE`. The window is **not** extended to chase a result, and the
threshold is **not** lowered.

## Trials

Configurations evaluated by this study: **0** — it is an audit and a
specification, and searches no parameter space. Cumulative total from
`REGISTRY.md` before this study: **~106,100**. Unchanged by S001.

## What each outcome licenses

| Outcome | What follows |
|---|---|
| PASS | Instrumentation proceeds; the book advances to a frozen-parameter forward sample. Still not live capital. |
| FAIL | The book stays journal-only. The instrument was adequate; the edge was not there. |
| KILL | The book is retired. |
| **NOT MEASURABLE** | The apparatus cannot produce the evidence. Says nothing about the edge. Either build the specified instrument or invoke "nevermind" — an operator decision, not a research one. |
| INCONCLUSIVE | Sample insufficient; state the sample that would suffice. |

## Threats to validity anticipated in advance

- **Adjudicating a fill without placing an order is an inference, not an
  observation.** Whether a limit resting at the bid *would* have filled cannot be
  known from quotes alone — it depends on queue position, which the data does not
  contain. Any quote-based adjudication is therefore an upper bound on fill
  probability and will flatter the book.
- **Survivorship in the candidate set.** Candidates appear only in elevated vol;
  measured capture in those windows may not generalise to the regimes in which
  the book would otherwise sit idle.
- **Holidays are not modelled** in session classification. The audit window
  contains no US market holiday, and any miss would over-count RTH, never
  under-count it — so the bias runs against this study's own conclusion.
- **Off-hours snapshots may still carry live-looking quotes**, making stale data
  hard to detect from the record alone. Treated as inadmissible on timestamp
  rather than on quote inspection, which is the conservative choice.
