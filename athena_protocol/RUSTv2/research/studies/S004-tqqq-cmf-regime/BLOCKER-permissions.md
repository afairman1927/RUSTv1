# S004 blocker — TQQQ resolves to "denied" under the current permission file

**Found:** 2026-08-24 · **Status:** documented, **not fixed** — changing this
touches live permission resolution and needs operator sign-off.

## The conflict

`account_permissions.json` (schema `athena_account_permissions_v2`, updated
2026-08-03) lists **TQQQ in two places that contradict each other**:

| Key | Contains TQQQ | Meaning |
|---|---|---|
| `public.leveraged_universe` | yes — `["TQQQ", "QLD", "SQQQ", "SSO", "UPRO", "SPXU"]` | Public.com is *permitted* to trade it |
| `leveraged_blacklist` (top level) | yes — first entry | modules must *never* touch it |

## Why it fails closed

`_leveraged_blacklist_note` states the intended semantics:

> "Modules union this with their own built-in fallback set, so a missing or
> unreadable file never widens permissions."

A **union** is unconditional. A new `tqqq_brain.py` that follows the documented
pattern would union the top-level blacklist into its exclusion set and then
refuse its own only symbol. The book would fail closed on itself.

The note scopes the blacklist's *intent* narrowly — "currently the MR screener
on IBKR" — but that scope lives in a comment, not in the data structure. Nothing
in the file marks the blacklist as IBKR-only.

## Why this is not a bug to just fix

The fail-closed behaviour is deliberate and correct. `CLAUDE.md`: *"Modules fail
closed when the permissions file is missing — keep it that way."* The defect is
that the blacklist is **compartment-blind**, not that it is enforced.

Two resolutions, both requiring sign-off:

**Option A — scope the blacklist per compartment.** Move it under `ibkr` as
`ibkr.leveraged_blacklist`, leaving a top-level `_default_leveraged_blacklist`
as the fallback used when `ATHENA_ACCOUNT` is unset or unrecognised. Preserves
fail-closed; makes the existing comment true in the data.
*Touches:* `mean_reversion_screener.py` and every module reading the top-level key.

**Option B — precedence rule.** Keep the file shaped as it is; add that an
explicit `<compartment>.leveraged_universe` entry *overrides* the blacklist for
that compartment only. Smaller diff, but encodes precedence in code rather than
in the file, which is the pattern v2 was written to get away from.

**Recommendation: Option A.** The file describes itself as "single source of
truth for per-connector compartments"; a global blacklist that ignores
compartments contradicts that.

## What S004 needs — nothing

S004 is read-only historical analysis of QQQ/TQQQ daily bars. It places no
orders and touches no permission resolution. **This blocker does not gate S004.**

It gates **S005** (the journalled two-playbook book), and it would gate any
order code after that. Resolving it before S005 rather than during is the cheaper
ordering.

## Also noted

`ATHENA_ACCOUNT` is **unset** in the current environment (`$env:ATHENA_ACCOUNT`
is empty). Permission resolution is keyed on it. Whatever it defaults to when
unset should be confirmed to be the *most* restrictive compartment, not the
first one in the file.
