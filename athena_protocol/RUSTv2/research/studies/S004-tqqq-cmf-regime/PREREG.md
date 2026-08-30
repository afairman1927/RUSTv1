# S004 — Pre-registration: does Chaikin Money Flow classify TQQQ day-type?

**Written:** 2026-08-24
**Status:** written before results were examined · **not to be edited after**
**Registry status:** REGISTERED in `REGISTRY.md` 2026-08-29 on operator approval.
Execution BLOCKED — see `BLOCKER-permissions.md`.

> Editing this file after seeing results converts a test into a search. If the
> rule turns out to be wrong, open a new study and record in `REGISTRY.md` that
> it was motivated by this one's outcome.

---

## Standing objection, recorded before the study begins

`PROTOCOL.md` exists because `ATHENA_RETROSPECTIVE_2026-07-21.md` found that
Athena's response to an unresolved edge question "had repeatedly been to build
another brain or another validator rather than to close the question."

**S003 has sat unrun since 2026-08-13.** `REGISTRY.md` names it the
highest-value open study, blocked on nothing. It decides whether the VIX-MR book
lives or dies. S004 opens a new instrument and a new signal family while that
question is open.

This is recorded here, in the study itself, so that the decision to proceed is a
deliberate one rather than a drift. S004 is cheap, journal-only and risks no
capital — but it is not a substitute for running S003, and a PASS here does not
make the VIX question less open.

**Operator decision (2026-08-24):** proceed with S004 pre-registration; S003
remains outstanding.

---

## Question

Using only information available at the prior close, does a Chaikin Money Flow
signal on the QQQ/TQQQ pair classify the *following* TQQQ session as a trend day
or a mean-reversion day at a rate materially above its unconditional base rate?

## Why it matters

The operator's stated goal is to trade TQQQ with a trend playbook on trend days
and a mean-reversion playbook on reversion days. That design requires a
classifier that works *before* the session it classifies. If no such classifier
exists, the two-playbook architecture cannot be built — regardless of how good
either playbook is in isolation.

**The decision that hangs on it:** whether to build `tqqq_brain.py` with
regime-conditional geometry at all. A FAIL means build a single-playbook book or
none; it does not mean CMF is worthless as a directional signal, which is a
different question this study does not ask.

**Doctrine check.** `REGISTRY.md` external-evidence row 3 records Athena's
adopted build order: *naked signal → risk/sizing → uncorrelated combination →
regime gating on top*, and notes that Athena currently violates it — regime is
entangled inside the VIX-MR signal, which is precisely why the 2026-08-03 FAIL
could not be interpreted (S003 exists to untangle it).

S004 is deliberately scoped so that it does not repeat that mistake. It tests
the *classifier alone*, with no playbook attached and no parameter search. The
classifier is the object under test, not a modifier bolted onto something else.
Whether a playbook pair built on top of a working classifier makes money is
**S005**, and is not pre-registered here.

## Hypothesis

**H1:** the TREND-day rate conditional on the CMF divergence signal's top
quintile exceeds the unconditional TREND-day base rate by ≥ 10 percentage
points.

**H0:** conditional and unconditional TREND-day rates are indistinguishable —
CMF carries no day-type information on this complex.

**Direction stated in advance:** I expect a small positive effect, on the order
of 3–7 pp — detectable but *below* the 10 pp bar, giving a FAIL. Reasoning: the
mechanism (leverage crowding precedes amplified moves) is real, but CMF is a
poor instrument for measuring it (see threat 2). Recording this expectation now
so it can be scored against the outcome.

## The mechanism being tested — stated so it can be attacked

TQQQ's price is pinned to QQQ's daily return × 3 by creation/redemption. Flow
into TQQQ therefore does **not** form TQQQ's price the way flow forms a single
stock's price. `CMF(TQQQ)` measures demand for the *leveraged wrapper*, not
price-forming pressure.

The divergence `D = CMF(QQQ) − CMF(TQQQ)` is the quantity of interest: when
underlying flow is neutral but wrapper flow is extreme, that is retail crowding
into leverage. Leveraged-ETF end-of-day rebalancing is mechanically
trend-amplifying — funds must buy into strength and sell into weakness to
maintain constant exposure — so heavy crowding plausibly precedes trend days
rather than reversion days.

If that mechanism is absent, `D` is just two noisy indicators differenced, and
the study should say so.

## Population and availability window

- **Universe:** QQQ and TQQQ. Two instruments, no universe selection, no
  screening step.
- **Availability:** QQQ listed 1999-03-10. **TQQQ listed 2010-02-09** and binds
  the sample. Test window therefore **2010-02-09 → 2026-08-22**, approximately
  4,150 trading days.
- **What this window structurally excludes,** per Rule 2: the 2000 and 2008
  drawdowns. The sample is post-GFC and predominantly bull. A day-type
  classifier fitted here has seen COVID-2020 and 2022 and very little else by way
  of sustained bear regime. Any PASS is conditional on that; it is not evidence
  the classifier survives a regime the sample does not contain.
- **External evidence relied upon:** **none.** Recording explicitly, per Rule 2,
  that the AI-Pathways 478/524 result must **not** be cited in this study's
  report. It was established on 30 assets with >10 years of history as of that
  study — a filter that *excludes TQQQ-era instruments by construction*, and the
  source names XLC as such an exclusion. It tested directional daily-bar
  strategies, not day-type classification. It cannot speak to this question.

## Data

| Input | Admissibility |
|---|---|
| QQQ daily OHLCV, 2010-02-09 → 2026-08-22 | split/dividend-adjusted; regular sessions only |
| TQQQ daily OHLCV, same window | **split-adjusted — mandatory, see below** |

**Excluded at Qualify:**

1. **Half sessions.** Day-after-Thanksgiving, Christmas Eve and July 3 early
   closes compress the range and distort `H−L`. Excluded by NYSE calendar, not
   by inspecting the bars.
2. **Any day where `H == L`** — the Directional Efficiency denominator is zero.
   Expected count ~0 for these instruments; recorded so a nonzero count is a
   data-quality alarm, not a silent drop.
3. **Days with zero or missing volume** on either leg — CMF is undefined.
4. **The first 20 trading days** of the window, consumed by the CMF lookback.

**TQQQ splits are a correctness gate, not a footnote.** TQQQ has split multiple
times since 2010. Unadjusted prices produce spurious `H−L` ranges and spurious
volume steps on split dates, which would corrupt both the label and the
predictor. The manifest must record the adjustment source, and the run must
assert no single-day close-to-close move exceeds ±40% (a 3× ETF on a 13.3% QQQ
day — beyond anything in the sample) and fail loudly if one appears.

## Method

### The label — day-type, defined before any data is seen

**Directional Efficiency:** `DE = |Close − Open| / (High − Low)`, on TQQQ, range
[0, 1]. High DE means the session closed far from where it opened relative to
the ground it covered — a trend day. Low DE means it covered ground and came
back — a reversion day.

Thresholds, fixed now:

| DE range | Label |
|---|---|
| `DE ≥ 0.60` | **TREND** |
| `DE ≤ 0.30` | **REVERSION** |
| otherwise | **NEITHER** — retained in the base-rate denominator, never counted as a hit |

DE is computed from day *t*'s own bar. It is the **target**, not a feature. No
predictor may use any day-*t* information.

### The predictor

Standard Chaikin Money Flow, period 20, computed through day *t−1*'s close:

```
MFM = ((C − L) − (H − C)) / (H − L)
MFV = MFM × Volume
CMF = Σ(MFV, 20) / Σ(Volume, 20)
```

- **Primary (confirmatory):** `D = CMF₂₀(QQQ) − CMF₂₀(TQQQ)`, ranked into
  quintiles over a trailing 252-day window (not the full sample — that would
  leak future distribution into the ranking).
- **Secondary (exploratory, labelled as such in the report):** `CMF₂₀(QQQ)` and
  `CMF₂₀(TQQQ)` taken alone.

Period 20 is fixed. **No sweep over the period.** Sweeping it is what turns one
trial into twenty and is the behaviour this protocol exists to prevent.

### Procedure

1. Build the manifest — hash both input files, record row counts and date ranges.
2. Apply the Qualify exclusions above; report every count excluded and why.
3. Compute DE labels and CMF predictors.
4. Split **chronologically**: first 60% in-sample for sanity inspection only,
   final 40% out-of-sample. The decision rule is evaluated **on OOS only.**
   No shuffling — these are time series and shuffled splits leak.
5. Compute the TREND-day rate in the top quintile of `D` versus the
   unconditional TREND-day rate, OOS.
6. Bootstrap the difference — **stationary block bootstrap, mean block 10 days**,
   10,000 resamples, seed recorded. Plain i.i.d. resampling is invalid here:
   day-type clusters, and i.i.d. bootstrap would understate the CI badly.
7. Apply the decision rule mechanically.

`analyze.py` is read-only, writes only inside this study directory, and ships a
`--self-test` that runs offline on synthetic bars with a known planted effect.

## Decision rule — BINDING

> The CMF day-type classifier advances only if, on **≥ 500 admissible
> out-of-sample trading days**, the TREND-day rate conditional on the top
> quintile of `D` exceeds the unconditional out-of-sample TREND-day base rate by
> **≥ 10 percentage points**, with the 95% stationary-block-bootstrap confidence
> interval on that difference **excluding zero**.

**Why 10 pp.** Below roughly this margin the classifier cannot pay for the cost
of being wrong. Misclassifying a reversion day as a trend day does not merely
forgo profit — it applies a momentum playbook to a fading tape, which loses
money actively. A classifier needs real separation to be worth its own
complexity, and a 3 pp edge is not it.

**Kill threshold:** if the difference is **≤ 2 pp** or the 95% CI straddles
zero, retire CMF as a day-type classifier for the QQQ/TQQQ complex. Revisiting
would require a different flow measure — one that does not discard gaps (threat
2) — not a reparameterisation of CMF.

This kill is **narrow and its scope is stated now** so it cannot be overread
later: it retires *CMF as a day-type classifier on this pair*. It does not
retire CMF as a directional signal, does not retire day-type classification by
other means, and says nothing about TQQQ as an instrument.

**If the sample is not reached:** verdict is `INCONCLUSIVE`, stating the number
of OOS days that would suffice. Not an extension of the window, not a
re-splitting to manufacture observations.

## Trials

Configurations this study evaluates: **3** — one confirmatory (`D`), two
exploratory (`CMF(QQQ)`, `CMF(TQQQ)`) which are reported as exploratory and
**cannot** produce a PASS on their own.

Cumulative total from `REGISTRY.md` before this study: **~106,100**. Any
selection statistic uses **106,103**.

**An honest qualification on that number, pre-registered.** The ~106,100 prior
trials were run against *VIX intraday* data. This study runs against *QQQ/TQQQ
daily* bars — a tape Athena has not previously mined. The cumulative figure
therefore overstates the selection pressure on *this specific* data in a way it
does not for a VIX study.

That cuts one way only, and the opposite caveat is larger: CMF is a widely
published indicator that thousands of practitioners have tested on Nasdaq
proxies for two decades. The relevant selection effect here is **not** Athena's
trial count — it is survivorship in the public indicator literature, which no
count in `REGISTRY.md` captures. A PASS on a famous indicator deserves *more*
scepticism than a PASS on a novel one, not less.

## What each outcome licenses

| Outcome | What follows |
|---|---|
| **PASS** (≥10 pp, CI excludes 0) | The classifier has day-type information. Licenses **S005** — building and journalling a two-playbook TQQQ book, journal-only, no order code. Does **not** license capital, does not clear any of the four promotion gates. |
| **FAIL** (2–10 pp, or CI straddles 0) | Insufficient separation to carry a two-playbook design. Build a single-playbook TQQQ book or none. Do **not** sweep the CMF period to rescue it. |
| **KILL** (≤2 pp or CI straddles 0) | CMF retired as a day-type classifier for this pair. Record in `REGISTRY.md`. A different flow measure would be a new study with a new ID. |
| **INCONCLUSIVE** | Fewer than 500 admissible OOS days. State what would suffice. |
| **NOT MEASURABLE** | Split-adjusted TQQQ history unobtainable, or volume data fails admissibility. |

## Threats to validity anticipated in advance

1. **This study tests classification, not profitability.** A classifier can clear
   10 pp and still lose money once spreads, slippage and the cost of being wrong
   on the other 80% of days are counted. A PASS routes to S005, never to capital.

2. **CMF structurally discards gaps, and TQQQ gaps at 3×.** The money-flow
   multiplier uses only `H`, `L`, `C` — the open does not appear. A session that
   gaps 4% and then trades flat registers as *neutral* flow, even though the gap
   was the entire move. On a 3× ETF a large share of total movement arrives
   overnight, so CMF is blind to it by construction. **This is the single largest
   threat and it is a defect of the instrument, not of the sample.** It is the
   main reason the stated expectation is a FAIL.

3. **The 0.60 / 0.30 DE thresholds are a priori but arbitrary.** They are fixed
   before results and will not be moved. But a different pair could give a
   different verdict, and that sensitivity is *not* explored here — exploring it
   would reintroduce the search. Recorded so the baseline is not later described
   as assumption-free. It is not.

4. **Base-rate drift.** TREND-day frequency is not stationary; it rises in
   high-volatility periods. A predictor correlated with volatility could clear
   the bar by tracking that drift rather than by classifying anything. The report
   **must** show the conditional and unconditional rates *per calendar year*, and
   a PASS driven by two or three years is a fragile PASS and must be labelled one.

5. **Post-GFC sample only.** See Population. TQQQ's whole history is one broad
   macro regime.

6. **Volume comparability across the pair.** QQQ and TQQQ have very different
   holder bases and turnover. Differencing two CMFs computed on different
   liquidity profiles may produce a quantity dominated by structural level
   differences rather than by flow divergence. The report must show the marginal
   distributions of both CMF series before interpreting their difference.

7. **Quintile ranking on a trailing 252-day window** is itself a choice. A
   shorter window is noisier; a longer one is staler. Fixed at 252, not swept.

8. **Success would create a new entanglement.** If the classifier works and S005
   builds a two-playbook book on it, regime is once again inside the signal path
   — the exact condition that made the VIX-MR walk-forward uninterpretable and
   necessitated S003. **S005 must therefore pre-register a naked-playbook
   baseline** (each playbook run unconditionally, no classifier) alongside the
   conditional version, or it will be untestable in the same way. Recorded here
   because the time to notice this is before the book is built, not after.
