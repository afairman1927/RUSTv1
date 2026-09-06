# S006 — Pre-registration: cross-session handoff as a pre-open regime forecast

**Written:** 2026-08-29
**Status:** written before results were examined · **not to be edited after**

> Editing this file after seeing results converts a test into a search. If the
> rule turns out to be wrong, open a new study and record in `REGISTRY.md` that
> it was motivated by this one's outcome.

---

## Question

Does a regime forecast built **only** from the Asian and European sessions and
the US pre-market predict the character of the coming US session more accurately
than assuming today resembles yesterday?

## Why it matters

The operator reads global liquidity flow by hand and believes the overnight
handoff carries information about the US day. That belief currently drives
discretionary decisions but has never been written down before the open or
scored after the close.

Two decisions hang on the answer:

1. **Whether to build the Handoff Engine at all.** A composite that cannot beat
   persistence is a more expensive way to say "same as yesterday", and the
   engineering should not proceed.
2. **Whether regime may ever gate the VIX playbook.** `vix_playbook.py` is a
   fade book and is structurally short trend; the intended use of a regime call
   is to suppress it in hostile conditions. A gate that fires on a forecast no
   better than persistence would suppress real trades for no reason.

If neither decision would change on the result, this is not a study. Both would.

## Hypothesis

**H1 (directional):** a fixed-weight composite of cross-session handoff scores,
the current 9-state regime label, the transition detector's candidate regime,
and the OU volatility forecast, evaluated at 08:45 ET, predicts the realized US
session regime label **more accurately than the persistence baseline** (today =
yesterday's realized label), on the same sessions.

**H0:** the composite's accuracy is less than or equal to persistence.

The direction is stated: the composite must be **better**. Equal is a failure,
not a tie.

## Population and availability window

**Universe — every instrument named:**

| Role | Instrument | Source |
|---|---|---|
| US volatility | `^VIX`, `VIX3M` | IBKR (CBOE) |
| Europe volatility | `V2TX.DE` | Yahoo chart endpoint |
| Japan volatility | `1552.T` | Yahoo chart endpoint |
| Hong Kong volatility | `^HSIVI` | Yahoo chart endpoint |
| UK volatility | `^VFTSE` | Yahoo chart endpoint |
| India volatility | `^INDIAVIX` | Yahoo chart endpoint |
| Developed ex-US equity | `EFA` | IBKR |
| Emerging equity | `EEM` | IBKR |
| USD | `UUP` | IBKR |
| Long rates | `TLT` | IBKR |
| US high yield credit | `HYG` | IBKR |
| US session tape | `SPY`, `QQQ` | IBKR |

**Availability — recorded before the test, because it constrains the inference:**

`regional_vol_fetcher.py` documents in its own source that several of these are
already degraded:

- `^V2TX` was **delisted from Yahoo in 2026**; the module substitutes `V2TX.DE`
  on Deutsche Börse. This is a different instrument with a different session and
  is not a like-for-like continuation of the prior series.
- `^VNKY` is **no longer served**; Japan is proxied by `1552.T`, an *ETF* on the
  Nikkei VI, not the index. ETF tracking error and its own liquidity are now in
  the signal.
- `^HSIVI` is annotated "may need alt source, **currently fails silently**".
- `^VFTSE` and `^INDIAVIX` are described as "sometimes missing".

**What this costs the inference, stated now:** of six regions, only the US is
served by a first-class feed. Europe and Japan are proxies; three regions may be
absent on any given day. A negative result therefore cannot distinguish "the
handoff carries no information" from "we could not measure the handoff". That
distinction is written into the outcome table below and must not be argued away
afterward.

**External evidence relied upon:** none. No published result is being imported,
so `PROTOCOL.md` Rule 2's population-matching trap does not apply here. In
particular this study does **not** rest on the AI-Pathways 478/524 figure, which
concerns daily-bar directional strategies on ≥10-year histories and says nothing
about intraday cross-session regime prediction.

**Test period:** forward only. Scoring begins the first session after this file
is committed and runs until the sample is reached. **No back-scoring**: the
inputs exist historically, so a retrospective run would be a search over a tape
already seen ~106,100 times (see Trials).

## Data

**Written by this study:**
- `session_forecast.jsonl` — one record per session, appended **before 08:45 ET**,
  never mutated. Resolution is appended as a separate keyed record.

**Read (existing):**
- `intl_regime_profile.json` — 9-state label and evidence block
- `regime_transition_forecast.json` — candidate regime, probability, `eta_minutes`
- `_vix_brain_state.json` — VIX, VIX3M, contango, z-score
- `_vix_regime_forecast.json` — OU regime probabilities
- `_dynamic_universe.json` — sector ranks

**Admissibility — decided now:**

A session is **scoreable** only if all hold:

1. The forecast record carries `frozen_at` ≤ `08:45:00 ET` on that date.
2. Every input in the record carries a source timestamp **strictly earlier** than
   `frozen_at`. Any record containing a later stamp is **void**, not corrected.
3. The session is a full US trading day. Half-days (early close) and holidays are
   excluded — the realized-regime formula assumes a full session.
4. The realized regime resolves to a definite label (not `UNKNOWN`).
5. `SPY` and `VIX` both have complete RTH data for the session.

Sessions failing 3–5 are excluded and **counted** in the report. Sessions failing
1–2 are void and counted separately, because a nonzero void rate is itself a
finding about the implementation.

**Ground truth — defined here to break the circularity.** The realized regime is
**not** the tracker's own end-of-day label; scoring a forecaster against a signal
it consumes is circular and would inflate accuracy for free. Realized regime is
computed from price only, by this fixed formula on the completed US session:

```
r_spy   = SPY close-to-close return
d_vix   = VIX close - prior VIX close

RISK_ON     if r_spy >  +0.25%  and  d_vix <  0
RISK_OFF    if r_spy <  -0.25%  and  d_vix >  0
STRESS      if d_vix > +1.5 pts  (overrides the above)
CHOP        otherwise
```

Thresholds are fixed now and are not tunable during the study. The 4-label space
is deliberately coarser than the tracker's 9 states: with a realistic sample the
9-state problem is not estimable, and pretending otherwise would produce a
confident number over near-empty cells.

## Method

1. **Handoff scorer.** For each completed prior session (Tokyo, London) compute
   direction, magnitude and volatility change. For each boundary (Asia→Europe,
   Europe→US pre-market) emit a continuation/reversal score in [-1, 1] with the
   bar count backing it. Sessions below the minimum bar count are marked
   `INSUFFICIENT` and contribute zero weight — never a defaulted zero score.
2. **Assemble inputs** at 08:45 ET, reusing existing code rather than
   reimplementing: `regional_vol_fetcher.RegionalVolFetcher.get_all()`,
   the `intl_regime_profile` mirror, `regime_transition_profile`'s forecast
   mirror, and the OU forecaster's output file.
3. **Composite.** A **single fixed-weight** linear combination producing one of
   the four labels plus a confidence in [0, 1]. Weights are set once, before the
   first scored session, and recorded in this file's companion `data_manifest.json`.
   **No weight search.** (See Trials.)
4. **Journal** the call with every input, every timestamp, and `frozen_at`.
5. **Resolve** after 16:15 ET: compute realized regime by the formula above,
   append correctness, Brier contribution, and per-signal attribution.
6. **Baseline** is computed on the identical session set: persistence =
   yesterday's realized label, using the same formula.

## Decision rule — BINDING

> The Handoff Engine advances to a consuming stage only if **≥ 60 scoreable
> sessions**, full US trading days with a definite realized label and zero
> point-in-time violations, show the composite beating persistence on **McNemar's
> exact test at p < 0.05 (one-sided)** *and* a **Brier score strictly lower than
> persistence** on the same sessions.

McNemar is the correct test because both forecasters predict the same days; only
the discordant pairs carry information. Accuracy difference alone is not the
statistic — two forecasters can differ in accuracy by chance on a shared sample.

**Kill threshold:** if ≥ 60 scoreable sessions accumulate and the composite fails
**both** clauses — McNemar p ≥ 0.05 **and** Brier ≥ persistence — the
cross-session handoff is retired as a regime predictor. Not re-weighted, not
re-windowed, not re-labelled. The next study, if any, must test a materially
different mechanism and must record in `REGISTRY.md` that it was motivated by
this outcome.

**If the sample is not reached:** the verdict is `INCONCLUSIVE`, or
`NOT MEASURABLE` if the void/exclusion rate exceeds 25%. The window is **not**
extended to chase significance.

**Void rate is itself a gate:** if > 10% of sessions are void under
admissibility rule 2, the verdict is `NOT MEASURABLE` regardless of accuracy —
a forecaster that intermittently sees the future is not measuring anything, and
its apparent accuracy would be the artifact rather than the finding.

## Trials

Configurations this study will evaluate: **1**. One fixed-weight composite,
specified before the first scored session and frozen for the duration.

Cumulative total from `REGISTRY.md` before this study: **~106,100**.

Any selection statistic uses **106,101**, not 1. This is the whole reason the
weights are fixed in advance: the tape has already been searched on the order of
10⁵ times, and a weight grid here — even a small one — would inherit that
selection burden and require a correction this sample cannot support. The
discipline is cheap now and impossible to retrofit later.

## What each outcome licenses

| Outcome | What follows |
|---|---|
| **PASS** | The forecast is real but still unconsumed. Licenses Phase 3 (vehicle map, sector lean) and a *warn-only* `fade_hostile` flag surfaced to the operator. Does **not** license gating the playbook, sizing off regime, or any capital decision — those need the four gates in `PROTOCOL.md` and the CURRICULUM trade-count bar on top of this. |
| **FAIL** | The composite as specified does not beat persistence. The handoff mechanism stays open as a question; this particular composite is done. Any successor must be pre-registered separately and counts as a new trial. |
| **KILL** | Both clauses failed on an adequate sample. Cross-session handoff is retired as a regime predictor for this system. The Handoff Engine is not built. Record the retirement in `REGISTRY.md` so it is not re-derived in a fortnight — the documented failure mode in `ATHENA_RETROSPECTIVE_2026-07-21.md`. |
| **NOT MEASURABLE** | Feed availability (the delisted/proxied/silently-failing regions above) or the void rate prevented a fair test. Licenses **only** fixing the data layer — a first-class Europe/Japan feed — and re-running as S00N. Explicitly does **not** license concluding the handoff carries no information. |
| **INCONCLUSIVE** | Sample not reached in the intended window. Report and stop. No extension. |

## Threats to validity anticipated in advance

1. **Lookahead through the freeze.** The dominant risk. Any input stamped at or
   after 08:45 makes the result meaningless while making it look excellent. This
   is why rule 2 voids rather than corrects, and why the void rate is a gate.
   The same failure made the MR screener's headline hit-rate indistinguishable
   from a random walk.
2. **Persistence is a strong baseline.** Regimes are sticky; "same as yesterday"
   will score well. Beating it is a high bar and is supposed to be.
3. **Label imbalance.** If the sample is mostly `CHOP` or mostly `RISK_ON`, a
   degenerate forecaster that always emits the majority label may beat
   persistence on accuracy while carrying no information. Brier score is the
   second clause specifically to catch this, and the label distribution will be
   reported alongside the verdict.
4. **Proxy drift.** `1552.T` is an ETF standing in for an index and `V2TX.DE` is
   a different listing from the delisted `^V2TX`. Both can decouple from the
   thing they represent without any regime change occurring.
5. **Silent feed failure.** `^HSIVI` "fails silently" by its own documentation.
   An absent region must reduce confidence, never be read as a neutral reading —
   the `INSUFFICIENT` marker exists for this.
6. **Regime definition is a choice, not a fact.** The 4-label formula above is
   one defensible operationalization among several. A different threshold set
   would produce different ground truth. The formula is fixed in advance so that
   choice cannot be made after seeing which one flatters the forecast.
7. **Overlapping evidence.** The transition detector already consumes the intl
   tracker, so composite inputs are correlated. This inflates apparent
   confidence if treated as independent evidence; the composite must not
   multiply their probabilities as though they were.
8. **Operator contamination.** The operator sees the call before trading. If his
   discretionary decisions shift because of it, later trade outcomes are no
   longer independent of the forecast. This study scores the forecast against
   *price*, never against his P&L, specifically to stay clear of that.

---

**Companion artifacts required before any result is reported** (`PROTOCOL.md`
Rule 4): `data_manifest.json` hashing every input file and pinning the fixed
weights, and `REPORT.md` carrying the verdict — including an unglamorous one.
