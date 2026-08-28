# S001 §5.5 fill instrument — draft patch

**Written:** 2026-08-13 · **Status:** DRAFT. Nothing applied.
`brain/spread_capture_book.py` is unmodified (mtime 2026-08-03 06:27).
Per `CLAUDE.md` this patch writes to a journal and therefore needs explicit
sign-off before any of it lands.

---

## What S001 said was needed

Two independent shortfalls, both of which must close (`REPORT.md` §5.5):

| | observed | required | gap |
|---|---:|---:|---:|
| RTH observations per RTH day | 1.2 | 26 | **21.7×** |
| admissible candidates under current gate stack | 0 | 30 | — |

---

## Root cause found while drafting: nothing automated feeds this book

`spread_capture_book.py` does not fetch its own data. It takes
`--snapshot <file>` and is invoked by hand. A repo-wide search for callers
returns **only the module itself and S001's `analyze.py`** — no `.bat`, no
`.ps1`, no scheduled task, no `.vbs`.

The 20 snapshot filenames are UTC and show the signature plainly:

```
20260805_0213.json   → 22:13 ET  (prev day)
20260805_0411.json   → 00:11 ET
20260804_0611.json   → 02:11 ET
20260807_2005.json   → 16:05 ET
20260813_1242.json   → 08:42 ET  ← today, still pre-open
```

That is a person at a keyboard at 2am, not an instrument. It is the direct
mechanical cause of S001's finding that **46.5% of candidates were captured
with the options market closed** — and today's capture, taken 48 minutes before
the market opened, shows the pattern is still live.

**There is also no session check anywhere in the module.** Grep for
`RTH|is_rth|market_open|session` in `spread_capture_book.py` returns nothing.
Nothing has ever stopped an off-hours snapshot from being journalled.

So the cadence gap is not a tuning problem. **The instrument does not exist
yet.** Component C below is the real work; A and B are small.

---

## Component A — RTH session gate (small, do first)

Refuse to journal anything captured outside RTH. Cheap, and it stops the
inadmissible-data problem at source rather than filtering it in analysis.

```python
# ---- proposed addition near the other helpers ----
RTH_OPEN  = dtime(9, 30)
RTH_CLOSE = dtime(16, 0)          # options to 16:15; 16:00 is the conservative
                                  # bound and matches S001's classifier

def session_of(ts: datetime) -> str:
    """RTH | OFF_HOURS | WEEKEND, in ET. US holidays are NOT modelled --
    same limitation S001 recorded; a miss over-counts RTH, which runs
    against our own interest, so it stays conservative."""
    et = ts.astimezone(ET)
    if et.weekday() >= 5:
        return "WEEKEND"
    return "RTH" if RTH_OPEN <= et.time() <= RTH_CLOSE else "OFF_HOURS"
```

Then stamp `"session": session_of(now)` into the `scan` and `candidate` records
(`spread_capture_book.py:550` and `:591`), and refuse to journal probes when
session != `"RTH"`.

**Deliberate choice:** stamp-and-refuse rather than silently drop. A refusal
should leave a trace, the same way `sector_flow_scanner` writes to
`_dynamic_universe.err`. Suggest an `_spread_capture.err` line so a future
audit can count refusals instead of inferring them from absence.

---

## Component B — quote-probe records (the actual measurement)

`fill_metrics()` (`:369`) and `build_fill_line()` (`:611`) already compute
`fill_vs_spread` correctly and are self-tested at `:709-716`. **The machinery
is not broken.** The problem is that `kind: "fill"` requires a *realized* fill,
which requires an order, which `CLAUDE.md` forbids until fills are measured —
a closed loop.

S001's way out is quote-based adjudication: never place an order, instead record
a hypothetical resting limit and later check whether the market traded through
it.

Two new `kind` values on the existing schema:

```python
# kind: "quote_probe"  -- one per tracked contract per probe tick
{
  "ts": ..., "schema": "athena_spread_capture_v1", "kind": "quote_probe",
  "account": "public", "session": "RTH",
  "probe_id": "<uuid4>",            # joins to the adjudication record
  "symbol": "TQQQ", "osi": ...,
  "bid": ..., "ask": ..., "mid": ..., "quoted_spread_pct": ...,
  "resting_side": "bid",            # where a passive entry would sit
  "resting_limit": <bid>,           # the hypothetical order price
  "horizon_min": 30,
  "adjudication_method": "quote_through",
  "is_upper_bound": true            # see below -- stamped, never inferred
}

# kind: "probe_adjudication" -- written at ts + horizon_min
{
  "ts": ..., "schema": "athena_spread_capture_v1", "kind": "probe_adjudication",
  "probe_id": "<same uuid4>",
  "would_have_filled": true|false,
  "trigger": "ask_crossed_limit" | "no_cross" | "insufficient_quotes",
  "best_ask_in_window": ..., "n_quotes_in_window": ...,
  "fill_vs_spread": -0.5,           # by construction when resting at bid
  "is_upper_bound": true
}
```

**`is_upper_bound: true` is not decoration.** S001 §7 is explicit: queue
position is not in the data, so even a perfectly instrumented version of this
yields an *upper bound* on fill probability, and the real book will do worse
than whatever this measures. Stamping it in every record is what stops a future
reader — including me — treating these as observed fills. The gate threshold
should arguably be raised above 0.25 to absorb that bias, but changing a
pre-registered threshold is a new study, not a patch. **Flagging, not doing.**

**Schema versioning recommendation:** keep `SCHEMA = "athena_spread_capture_v1"`
and add new `kind` values rather than bumping to v2. Existing readers
(S001's `analyze.py`) filter on `kind`, so new kinds are inert to them, and the
journal stays append-only with no migration. Bump the schema only if an existing
field's *meaning* changes — which this patch does not do.

---

## Component C — the cadence runner (the blocker; does not exist)

26 probes per RTH day = one every 15 minutes, 09:30–16:00 ET. This needs a new
runner plus a scheduled task, following the existing autopilot pattern
(`School/autopilot_*.bat`: singleton guard, disclaimer dismiss, log + err split).

Sketch only — **I have not written this file**, because it is the piece that
actually needs your design input:

- `School/autopilot_spread_probe.bat` → loops or is fired every 15 min by Task
  Scheduler during RTH only
- fetches the chain snapshot for TQQQ/QLD (the Public.com MCP path this book
  already assumes), writes it to `_spread_capture_snapshots/`
- invokes `spread_capture_book.py --snapshot <file> --probe`
- a second pass adjudicates probes whose 30-minute horizon has elapsed

**Open design questions I should not answer for you:**

1. **Where do quotes come from at 15-min cadence?** The Public.com MCP is the
   obvious source, but 26 calls/day × 2 underlyings × N contracts may hit rate
   limits. Worth a single measured test before committing to the cadence.
2. **Adjudication needs quotes *between* probes**, not just at the horizon —
   "did the ask ever cross our limit in 30 minutes" cannot be answered from two
   endpoints. Either probe more finely, or accept a weaker
   `endpoint_only` adjudication and stamp it as such. This materially affects
   the 21.7× figure — endpoint-only adjudication is a different, weaker
   measurement than S001 assumed.
3. **Which contracts to track.** Tracking every usable contract inflates volume;
   tracking only gate-passing candidates reproduces the zero-yield problem,
   since the current stack has produced 0 RTH candidates in 3 scans.

Question 3 is the one I would think hardest about. If probes only fire on
gate-passing candidates, the instrument inherits the book's yield problem and
will collect nothing. My instinct is to probe a **fixed ATM contract set
regardless of gates** — that measures the *spread-capture mechanics* (do passive
limits fill in these names at all?) separately from the *signal* (is this a good
moment). Those are two different questions and S001's pre-registered rule is
really about the first. But that is arguably a change of question, so it is your
call, not mine.

---

## Sequencing and the freeze flag

You okayed `ATHENA_FREEZE_PARAMS=1` for the collection window. To make that
actually mean something:

1. Apply A (session gate) — small, low risk, stops inadmissible capture now.
2. Apply B (probe records) — no behaviour change; new record kinds only.
3. **Then** set `ATHENA_FREEZE_PARAMS=1` and only then start C's collection, so
   the whole sample belongs to one configuration.
4. Do not touch gate thresholds during the window. If the yield is zero after a
   month, that is a finding about the gates, and it needs its own study rather
   than a mid-window adjustment.

Getting the order wrong is the failure mode: if the freeze goes on before the
session gate lands, the sample contains off-hours records again and S001
repeats verbatim.

---

## What this patch does not do

- **No order code.** `CLAUDE.md` forbids it for this book until the journal
  supports it, and quote probes are not orders.
- **No change to gate thresholds** or to the pre-registered 0.25 capture rule.
- **No schema bump**, no rewrite of existing journal lines. Append-only holds.
- **No estimate of when the sample completes.** S001 §5.5 says that under the
  current stack, with observed yield of zero, no completion date can be
  estimated. Component C changes the cadence, not the yield — so that statement
  still stands until the first RTH candidate appears.

---

## Honest read on scope

You asked for both this and the naked-signal baseline. This one is **not a
day's work.** A and B are perhaps two hours. C is a new automated data-collection
service with rate-limit unknowns and an unresolved adjudication-granularity
question, and then **months of elapsed collection** before the rule can be
adjudicated at all.

The naked-signal baseline is the genuinely day-sized one, and it is also the
higher-value question — `REGISTRY.md` lists it as "the highest-value open study,
blocked on nothing." Its PREREG is not yet written; that is the remaining piece
from your "both."
