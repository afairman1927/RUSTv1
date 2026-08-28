# Athena — working instructions

Read this before touching anything. It is short on purpose.

## Where things live

| Path | What it is |
|---|---|
| `RUSTv2/brain/` | **LIVE.** Runs against real accounts. Changes here change trading behaviour. |
| `athena_protocol/brain/` (one level up) | **RESEARCH.** Backtest engine, walk-forward, funnel, reshuffle, metrics. Not in the live path. |
| `RUSTv2/research/` | Studies, protocol, registry. Read-only analysis of the above. |
| `*.jsonl` at RUSTv2 root | Journals. Append-only evidence. Never rewrite, never merge across books. |
| `_*`-prefixed files | Ephemeral state, gitignored. Safe to read, do not depend on. |
| `Downloads\warlord-options-terminal` | An old copy. **Do not edit.** |

Two brokers, permissions resolved from `account_permissions.json` keyed by
`ATHENA_ACCOUNT`: **IBKR** (no leveraged ETFs, no special, no futures options)
and **Public.com** (leveraged universe allowed). Modules fail closed when the
permissions file is missing — keep it that way.

## Research is governed by `research/PROTOCOL.md`

Any claim about whether an edge exists, how big it is, or whether something
should move toward live capital goes through that protocol. In short:

1. **Pre-register before you look.** Hypothesis, sample size, decision rule and
   kill threshold in `PREREG.md` first. If the rule isn't met, the answer is the
   kill — not a new slice. A failed study is a completed study.
2. **State the population and availability window.** Especially before citing
   external evidence — see the trap below.
3. **Count trials cumulatively** from `research/REGISTRY.md`, never per-study.
4. **Manifest or it didn't happen.** No result is reported without
   `data_manifest.json` hashing its inputs.
5. **Label exploratory work as exploratory.** Never present it as confirmatory.

Verdicts are one of PASS / FAIL / KILL / NOT MEASURABLE / INCONCLUSIVE.
Record the unglamorous ones honestly — that is what stops a question being
re-derived from scratch a fortnight later, which is this project's documented
failure mode (`ATHENA_RETROSPECTIVE_2026-07-21.md`).

## Traps that have already caught someone

- **The 478 number.** The AI-Pathways result (478 survivors, 64% mean reversion)
  is the 524 six-filter survivors **restricted to assets with >10 years of
  history** — the source names XLC as an excluded example
  (`School/_video_nLQhKkjkuWI_transcript.txt:296-306`). It therefore says
  nothing about newer leveraged ETFs, and nothing about *execution* edges: it
  validated directional daily-bar strategies. Never cite it without the
  qualifier. `VALIDATION_REORDER_2026-08-03.md:19` cites 524 unqualified.
- **Off-hours quote capture.** Chain snapshots taken outside 09:30–16:00 ET carry
  stale or artificially wide quotes and silently pollute spread baselines. Check
  session validity before using any quote-derived data (S001).
- **Superseded gate stacks.** Journalled records from before a gate was added are
  not evidence about the current configuration. Check the record carries the
  fields the current gates stamp (S001).
- **`intl_regime_profile` vs `intl_profile`.** `_sized_qty` reads the wrong
  attribute, so the intl size multiplier is permanently 1.0. Known, deliberately
  unfixed — it changes live sizing. Fix consciously, with the freeze on.

## Before changing live behaviour

- Nothing promotes to live without the four gates in `research/PROTOCOL.md`
  (walk-forward PASS → funnel PASS incl. 2× cost → reshuffle ROBUST → frozen
  forward sample meeting `CURRICULUM.md`'s trade count). Not enforced by code yet.
- Set `ATHENA_FREEZE_PARAMS=1` during any shadow-evidence window so the sample
  belongs to one configuration.
- **No order code for the spread-capture book** until its journal supports it.
- Ask before enabling anything, changing sizing, or writing to a journal.

## Book priority (operator, 2026-08-03)

1. **Public spread-capture** — only once fills demonstrably land our side of the
   book (`fill_vs_spread`). Until then, journal-only. Currently blocked: see
   `research/studies/S001-spread-capture-gate/`.
2. **VIX mean reversion (IBKR)** — runs the same gauntlet as everything else, no
   grandfathering. Failed its first honest walk-forward (2026-08-03).
3. **Cheap IBKR equity mean reversion**, gated by net-of-cost tradeable.

## Conventions

- Every analysis module ships a `--self-test` that runs offline. Keep it passing.
- Journals are append-only JSONL with a `schema` field. Books never share one.
- Reports live in `research/studies/` (studies) or `reports/` (operational).
- **No Notion.** Do not add reporting mirrors or reference the connector.
