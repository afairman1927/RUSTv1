# S002 blocker — the universe and turnover gates deadlock at small N

**Found:** 2026-08-30 · **Status:** documented, **not fixed** — changing these
constants touches a live module the scheduler runs at 16:30 every weekday, and
the pre-registration puts threshold recalibration out of scope until the
confirmatory rule is adjudicated.

Source: `results.json` Part A, window 2026-07-10 .. 2026-08-12, 16 recorded gate
failures. Not a weekend artifact — **all 16 fell on weekdays** (Mon 1, Tue 4,
Wed 3, Thu 3, Fri 5), every one at the scheduled 16:30 ET run.

## The deadlock

`sector_flow_scanner.py` cannot publish a universe, and the two gates that stop
it are causing each other.

**Stage 1 — the volume filter starves the candidate list.**

The pool is the constituents of the top `TOP_N_SECTORS_DEFAULT = 3` sectors,
drawn from `SECTOR_TICKERS`, which holds exactly 10 curated names per sector.
So ~30 candidates reach the filter. Each must clear
`TICKER_VOL_MULT_MIN = 1.5` — today's volume ≥ 1.5× that name's own 20-day
average, roughly a top-quintile volume day for the name.

Observed survivors, from `universe_size_distribution`:

| Universe size | Sessions |
|---|---|
| 0 | 1 |
| 1 | 5 |
| 2 | 4 |

All below `MIN_TICKERS = 3`. **`GATE_UNIVERSE` fired on 10 of 16 failures.**

**Stage 2 — at that size the turnover gate is arithmetically unusable.**

`TURNOVER_MAX = 0.70` is a churn ceiling expressed as a fraction of the
universe. On a small universe, turnover is quantised so coarsely that it can
barely move without exceeding the ceiling:

| N | Values turnover can take | Trips >70% at |
|---|---|---|
| 3 | 0% · 33% · 67% · 100% | 100% — i.e. any full rotation |
| 4 | 0% · 25% · 50% · 75% · 100% | **75% = 3 of 4 names** |
| 5 | 0% · 20% · 40% · 60% · 80% · 100% | 80% = 4 of 5 |
| 7 | … 57% · 71% · 86% · 100% | **71% = 5 of 7** |
| 20 | 5% increments | 75% = 15 of 20 |

Every observed turnover failure decodes exactly onto that lattice:

| Date | Reported | Decodes to |
|---|---|---|
| 2026-07-17 | 75.0% | 3 of 4 |
| 2026-07-23 | 85.7% | 6 of 7 |
| 2026-07-24 | 100.0% | full replacement of a 2–4 name list |
| 2026-07-28 | 85.7% | 6 of 7 |
| 2026-07-30 | 100.0% | full replacement |
| 2026-07-31 | 100.0% | full replacement |

**`GATE_TURNOVER` fired on 6 of 16.** A threshold meant to catch a suspicious
75% churn in a 20-name list is, in a 3-name list, tripped by rotating two names.

**Stage 3 — the failure is self-reinforcing.**

The fail-closed design preserves the prior file and writes nothing. That is
correct behaviour in isolation, but it feeds back: no write → the file ages →
past `PRIOR_FRESH_HOURS = 48.0` the turnover gate is **skipped entirely** →
only `GATE_UNIVERSE` can fire from then on.

`trailing_streak` records exactly that: **6 consecutive `GATE_UNIVERSE`
failures** at the end of the window. The system settles into the starvation
branch and stays there.

End state at the time of the Part A run:

- `published_universe.age_hours` = **208.35** against
  `max_age_hours` = **6.0** (35× the freshness limit)
- `published_universe.consumed_by_antigravity` = **false** — the downstream
  consumer was not reading it even on the days it did publish

## Why this is not a bug to just fix

Two of the three obvious repairs are threshold changes, and `PREREG.md` says:

> **Threshold recalibration is explicitly out of scope until this rule is
> adjudicated.** If the layer PASSes, threshold tuning becomes a legitimate
> follow-on study (S00N, new ID). If it FAILs or KILLs, the thresholds never
> mattered.

Loosening `TICKER_VOL_MULT_MIN` or raising `TURNOVER_MAX` *after* seeing that
the current values fail is precisely the move that converts a test into a
search. It must not be done inside S002.

There is a real distinction to hold onto here, and it should be written down
before any change rather than argued afterward:

- **Repairing a broken instrument** so measurement becomes possible is
  legitimate. A percentage-of-universe threshold applied to a 3-element set is
  not a calibration choice, it is a unit error — the gate cannot express the
  thing it was written to express.
- **Moving a threshold because the current value produced an unwelcome result**
  is tuning, and is forbidden here.

The turnover gate falls on the first side. The volume filter falls on the
second — 1.5× may simply be too demanding for a 30-name pool, but that is a
judgement about *strictness*, and changing it now would be tuning.

## Consequence for S002 the study

The confirmatory rule requires **≥60 paired proposal-days, ≥30 per arm**. The
dynamic arm produced a publishable universe on roughly 1 session in 5 across the
observed window. At that rate ≥30 days is about six months — and the days it
does publish are selected for unusually high constituent volume, so the sample
would be **biased, not merely slow**.

Under the pre-registration's own terms —

> **If the sample is not reached:** verdict is `INCONCLUSIVE` or
> `NOT MEASURABLE`. Not an extension of the window, not a relaxation of the
> pairing requirement.

— S002 is **NOT MEASURABLE under the current configuration**. This is not a
finding about the sector layer's value. It is a finding that the instrument
cannot currently produce the observations the question needs, and no amount of
waiting fixes that.

## What would unblock it

Recorded as options, not as a decision. All need operator sign-off because
`sector_flow_scanner.py` runs live on a schedule.

**Option A — make the turnover gate absolute at small N.** Trip only when
*both* `>TURNOVER_MAX` **and** at least K names changed (K≈5), or skip the gate
entirely below N≈8. Treats the unit error, changes no strictness, and is the
narrowest diff. This alone does not fix stage 1.

**Option B — widen the candidate pool.** `SECTOR_TICKERS` holds 10 names per
sector by construction, and the header says "refresh quarterly". Raising it to
25–30 per sector multiplies candidates by ~3 at unchanged filter strictness, so
it repairs stage 1 without touching a threshold. Costs a curation pass.

**Option C — raise `TOP_N_SECTORS_DEFAULT`.** Cheapest possible change, same
effect as B at smaller magnitude, but it alters what the sector layer *means* —
the layer exists to concentrate on the strongest sectors, and widening it
dilutes the thing being tested.

**Option D — leave it, and retire the layer.** The kill threshold in `PREREG.md`
fires on evidence the study cannot currently gather, so this would be a decision
taken on cost rather than on the pre-registered rule. It should be recorded as
such if taken.

**Recommendation: A + B together, then re-run as a new study ID.** A is a defect
repair, B restores measurability without a strictness change, and neither is a
post-hoc threshold move. S002 itself closes as `NOT MEASURABLE`; the repaired
instrument gets a fresh pre-registration so the trials are counted honestly
against the ledger.

## The reader-side blocker — separate, and larger than the gates

**Correction to an earlier draft of this note.** It claimed
`antigravity_scanner.py` "was not observed reading" the universe. That was
wrong on two counts, and the truth is worse.

First, `consumed_by_antigravity` does not measure consumption at all
(`analyze.py:190`):

```python
"consumed_by_antigravity": age_h <= DYNAMIC_UNIVERSE_MAX_AGE_HOURS,
```

It is a freshness test — `age_hours <= 6.0` — wearing the name of a
consumption test. At the Part A run the file was 208h old, so the field read
`false` as a restatement of `age_hours`, not as independent evidence. S002's
actual consumption test, `infer_active_universe`, returned
`UNKNOWN_EMPTY_RANKING`: antigravity's ranking was empty at 08:51 ET
(pre-open), so it could not determine which universe was live. Absence of
evidence, not evidence of absence.

Second, the wiring is present and correct. `antigravity_scanner._load_universe()`
reads the file, validates it, checks age against
`DYNAMIC_UNIVERSE_MAX_AGE_HOURS = 6.0`, and falls back cleanly. Nothing there is
broken.

**The defect is *when* it reads.** `antigravity_scanner.py:83`:

```python
TECH_UNIVERSE = _load_universe()      # module level — runs ONCE at import
```

with the author's own note directly above it at `:82`:

> *"without a full restart, call `_load_universe()` again from scan_loop."*

That reload was never added. The universe is therefore fixed for the entire
lifetime of the process. Combine that with the 6-hour window and the writer's
16:30 ET schedule and the consequence is structural:

> **antigravity can only ever consume the dynamic universe if the process
> starts between 16:30 and 22:30 ET on a day the scanner successfully wrote.**

It is a long-running daemon. That window is almost never hit. Observed:

| | |
|---|---|
| `_dynamic_universe.json` written | 2026-08-20 16:30:14 |
| freshness window closes | 2026-08-20 22:30:14 |
| antigravity last cold-start (`_watchdog_state.json`) | **2026-08-21 21:24:45** |
| age of the file at that moment | **~29 hours** |

So at startup it correctly rejected a stale file, loaded
`TECH_UNIVERSE_FALLBACK`, and has held it for nine days. The published universe
at the time was `["TRGP", "OGN", "MPC"]`, which shares **no symbols** with the
fallback `["SNAP","SOFI","PLTR","HOOD","RIVN","PLUG","CHPT","RIOT","MARA","INTC"]`
— so on any live session the set-membership test would be decisive.

**Why this outranks the gate deadlock.** Repairing the gates gets the file
*written*; it does nothing to get it *read*. Even at a 100% write rate, a daemon
that came up at 09:00 holds the fallback all day. S002's dynamic arm could
therefore never have accumulated paired proposal-days, whatever the gates did.

**Fix, when wanted:** exactly what the comment prescribes — call
`_load_universe()` from inside `scan_loop` rather than once at import, so a
universe published at 16:30 is picked up on the next scan cycle instead of the
next process restart. Small diff, live scanner, operator's call. Worth
confirming at the same time whether the 6-hour window is even the right shape
for a file that is written once daily after the close and read during the
following session — under the current numbers a file written at 16:30 is
already stale by the 09:30 open.
