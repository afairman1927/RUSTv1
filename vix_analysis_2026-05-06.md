# VIX Mean Reversion — Trade Log Analysis

**Report generated:** 2026-07-31 (scheduled task re-run)
**Source file:** `vix_trades.json` (root of `RUSTv1`)

**⚠️ Data note — read before trusting the numbers below:**
This file is not "yesterday's" trades. Its most recent modification date is 2026-05-22, and its trades span **2026-05-07 through 2026-05-22** (105 trades on 05-07, 37 on 05-13, 1 each on 05-21 and 05-22). A prior run of this same scheduled task on 2026-05-07 analyzed this file when it held only that day's 67 trades — this run reflects the file as it stands now (144 trades total), so the numbers below supersede that earlier report and are **not** a same-day-vs-same-day comparison. There is also a newer, actively-updated `vix_trades.json` under `athena_protocol/RUSTv2/` (modified today, 2026-07-31) that is the live system per current project layout — future runs of this task should likely point there instead of the `RUSTv1` root copy. This strategy trades **IBKR** (VIX options), not Public.com — the two are separate books (Athena=IBKR, BLAZE=Public.com leveraged ETFs) — nothing in this report touches a live brokerage account; it's a static analysis of the local JSON log.

---

## Headline Numbers

| Metric | Value |
|---|---|
| Total trade records | 144 |
| Closed trades (have a premium P&L) | 143 |
| Wins | 25 |
| Losses | 42 |
| Scratches (exactly $0.00 P&L) | 76 |
| Win rate (wins ÷ closed) | **17.5%** |
| Win rate excluding scratches (wins ÷ (wins+losses)) | **37.3%** |
| Avg hold time (all trades) | 0.95 min |
| Total premium P&L (per 1 contract, sum) | **-3.214** |
| Avg P&L per trade | **-0.0225** |

The raw win rate (17.5%) is misleading — **76 of 144 trades (53%) are `EOD flatten (OTM dump)` exits worth exactly $0.00**, not real losing trades. Those are options still open and out-of-the-money at end of day that got dumped for zero. Excluding scratch entries, the real win/loss record is 25W / 42L (37.3% win rate) — still a net loser overall (-3.214 total premium).

## What Worked

**Fast reversion exits are the only profitable bucket.** Closing as soon as VIX reverted for 1–2 consecutive ticks was the only exit style with positive total P&L:

| Exit reason | Trades | Wins | Total P&L | Avg hold |
|---|---|---|---|---|
| confirmed reversion (1/1 ticks) | 2 | 1 | **+0.633** | 0.84 min |
| confirmed reversion (2/2 ticks) | 34 | 24 | **+0.089** | 1.41 min |
| EOD flatten (OTM dump) | 70 | 0 | 0.000 | 0.08 min |
| held to expiration (ITM) | 1 | 0 | 0.000 (unlogged) | 0.08 min |
| peak give-back (dVIX 0.04→0.00) | 1 | 0 | -0.117 | 0.50 min |
| peak give-back (dVIX 0.03→0.01) | 1 | 0 | -0.105 | 0.75 min |
| confirmed reversion (6/6 ticks) | 8 | 0 | -0.847 | 2.41 min |
| **confirmed reversion (5/5 ticks)** | 27 | 0 | **-2.868** | 2.26 min |

**Morning entries (7–8am ET) worked; midday entries never won:**

| Entry hour (ET) | Trades | Win rate | Total P&L |
|---|---|---|---|
| 07:00 | 15 | **73.3%** | +0.055 |
| 08:00 | 13 | **69.2%** | +0.035 |
| 09:00 | 14 | 21.4% | -0.301 |
| 10:00 | 22 | **0.0%** | -1.078 |
| 11:00 | 24 | **0.0%** | -1.254 |
| 12:00 | 20 | **0.0%** | -1.004 |
| 13:00 | 13 | 7.7% | +0.348 (one big winner, biggest win of the log) |

The entire positive side of the ledger came from 07:00–08:00 plus one 13:00 outlier trade. Every hour from 09:00 through 12:00 was a net loser — 60 trades, only 4 wins.

## What Didn't Work — The Core Problem

**The `5/5-tick` and `6/6-tick` reversion-confirmation exits account for essentially all the losses.** Combined they lost -3.715 (35 trades, **0 wins**) against a total log P&L of -3.214 — i.e., these two categories alone lost more than the entire log's net loss; the 1/1 and 2/2-tick exits are actually profitable and partially offset them.

**Root cause:** waiting for more tick confirmations before exiting is not "more conviction" — it means the position sat through more adverse chop first. Every single trade in the 5/5 and 6/6 buckets lost money. This is a strong, consistent signal that the reversion-confirmation logic degrades badly past 2 ticks and should exit fast (1–2 ticks) rather than waiting for 5–6.

**Side bias:** CALL entries (VIX below lower band, betting on reversion up) lost more than PUT entries — CALL: -2.279 total / 16.2% win rate vs PUT: -0.934 total / 18.8% win rate. Both sides lose, but CALL side lost roughly 2.4x as much.

**Z-score threshold isn't discriminating well:** win rate is roughly flat across |z|-score buckets (15.8% → 21.4% → 15.4% → 16.7% as |z| increases from 2.0 to 4.0+). Entry z-score magnitude alone is not predicting outcome here — a tighter/looser z threshold by itself probably won't fix this; the exit logic (see above) is the dominant lever.

**Biggest single loss:** -0.170 premium, a CALL held 5.1 minutes on 2026-05-13, exited via `confirmed reversion (5/5 ticks)` — a direct illustration of the "wait too long" problem.

**Biggest single win:** +0.633 premium, a PUT held 1.4 minutes on 2026-05-22, exited via `confirmed reversion (1/1 ticks)` — fast exit, VIX moved 17.39 → 16.52 during the hold.

## Recommendations for Next Session

1. **Cap tick-confirmation at 2 ticks max.** The 5/5 and 6/6-tick exits are the whole story here — 35 trades, 0 wins, -3.7 combined P&L. If the brain currently lets the confirmation window extend that far under some regime, revert to a fast (1–2 tick) exit or dig into why losers are being held that long.
2. **Concentrate entries in the 07:00–08:00 ET window** and investigate what regime condition made 09:00–12:00 a dead zone across four separate trading days in this log (60 trades, 4 wins).
3. **Re-examine CALL-side (lower-band / reversion-up) entries** specifically — they're the larger loss contributor by a 2.4x margin over PUTs. Consider asymmetric tuning of the lower-band threshold vs. the upper band.
4. **Track win-rate-excluding-scratches (37.3%) as the real quality metric**, not the raw 17.5% figure — and separately track the scratch rate itself (53% here) as a "how often did we fail to confirm reversion before EOD" indicator, since that's high enough to be its own problem.
5. **Point this scheduled task at the live file going forward.** `athena_protocol/RUSTv2/vix_trades.json` was modified today; the `RUSTv1` root copy hasn't been touched since 2026-05-22 and is effectively a frozen historical snapshot from an earlier iteration of the strategy.
