# S0NN — <title>

> **VERDICT: <PASS | FAIL | KILL | NOT MEASURABLE | INCONCLUSIVE>** — <one line
> stating the finding and what it means for the decision at hand.>

**Date:** <YYYY-MM-DD> · **Pre-registration:** [`PREREG.md`](PREREG.md) ·
**Artifacts:** [`results.json`](results.json), [`data_manifest.json`](data_manifest.json)

---

## 1. Question and pre-registered rule

The question, then the decision rule **quoted verbatim from `PREREG.md`** so the
reader can check it was not moved.

## 2. Population and availability

Universe, availability windows, and the standing of any external evidence relied
on — including whether it was established on a population containing this one.

## 3. Data and provenance

Inputs with row counts and SHA-256 (from `data_manifest.json`), date range, and
how the corpus was obtained.

### Qualification (what was excluded, and why)

The hygiene gate. Counts in, counts excluded, counts admissible. This section
appears **before** any result.

## 4. Method

What was computed, reusing which existing functions. Anything non-obvious about
the procedure.

## 5. Results

Numbers, each traceable to `results.json`. Tables over prose for anything with
more than three figures.

## 6. Robustness

How the result behaves under stress: cost doubling, reshuffling, subsample
splits, alternative specifications. If none was run, say so and say why.

## 7. Threats to validity

Both directions. Where the result could be wrong in the direction that flatters
the conclusion, and where it could be wrong against it.

## 8. Adjudication

The rule applied mechanically. State met / not met and the verdict that follows.

## 9. What this does and does not license

The section that prevents re-derivation. Be explicit about what remains open —
a negative result on one configuration is not a negative result on an idea.

## 10. What changes as a result

Concrete consequences: what stops, what starts, what is now gated on what.

## 11. Reproduction

```bash
<the one command>
```

Code SHA-256 / commit, seed, and the expectation that re-running reproduces every
figure above. Note any non-determinism.
