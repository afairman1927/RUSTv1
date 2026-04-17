"""
Athena Auto-Launcher — Premarket Scanner + Bot Startup

Workflow:
  1. Start at 4:00 AM (or whenever you run it)
  2. Run the premarket scanner every 15 minutes until 9:25 AM
  3. At 9:25 AM: finalize the watchlist from the best scanner results
  4. At 9:35 AM: launch the Tauri app (npm run tauri dev)

Usage:
  python athena_launcher.py               # Full auto mode
  python athena_launcher.py --scan-only   # Just scan, don't launch
  python athena_launcher.py --launch-now  # Skip scanner, launch immediately
"""

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

# ── Paths ────────────────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).resolve().parents[2]
BRAIN_DIR = Path(__file__).resolve().parent
SCANNER_SCRIPT = BRAIN_DIR / "premarket_scanner.py"
CANDIDATES_PATH = BRAIN_DIR / "premarket_candidates.json"
WATCHLIST_PATH = PROJECT_ROOT / "athena_protocol" / "operator_overrides.json"
ENV_PATH = PROJECT_ROOT / ".env"

# ── Config ───────────────────────────────────────────────────────
SCAN_INTERVAL_MIN = 15       # Re-scan every 15 minutes
MAX_WATCHLIST = 6            # Max tickers in watchlist (keep focused)
BOT_START_DELAY_SEC = 300    # 5 minutes after market open (9:35 AM)
MIN_VOL = 0.60               # 60% annualized vol minimum
MAX_PRICE = 80.0             # Max underlying price


def get_market_times():
    """Get today's key market times in local timezone."""
    today = datetime.now().replace(second=0, microsecond=0)
    return {
        "scan_start": today.replace(hour=4, minute=0),
        "scan_end": today.replace(hour=9, minute=25),
        "watchlist_set": today.replace(hour=9, minute=28),
        "bot_start": today.replace(hour=9, minute=35),
        "market_open": today.replace(hour=9, minute=30),
    }


def run_scanner():
    """Run the premarket scanner and return candidates."""
    print(f"\n[LAUNCHER] Running premarket scanner at {datetime.now().strftime('%H:%M:%S')}...")

    try:
        result = subprocess.run(
            [
                sys.executable, str(SCANNER_SCRIPT),
                "--skip-options",
                "--min-vol", str(MIN_VOL),
                "--max-price", str(MAX_PRICE),
                "--save",
            ],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=str(PROJECT_ROOT),
        )

        if result.returncode != 0:
            # Scanner often returns 1 due to stderr warnings, check stdout
            pass

        # Print scanner output
        for line in result.stdout.splitlines():
            if line.strip():
                print(f"  {line}")
        for line in result.stderr.splitlines():
            if "Error" in line or "SCANNER" in line:
                print(f"  {line}")

        # Load candidates
        if CANDIDATES_PATH.exists():
            data = json.loads(CANDIDATES_PATH.read_text(encoding="utf-8"))
            candidates = data.get("candidates", [])
            print(f"[LAUNCHER] Scanner found {len(candidates)} candidates")
            return candidates

    except subprocess.TimeoutExpired:
        print("[LAUNCHER] Scanner timed out after 120s")
    except Exception as e:
        print(f"[LAUNCHER] Scanner failed: {e}")

    return []


def build_watchlist(candidates: list[dict]) -> list[dict]:
    """
    Build the trading watchlist from scanner candidates.
    Prioritize: 3x leveraged ETFs > 2x > volatile smallcaps.
    """
    # Score candidates
    scored = []
    for c in candidates:
        score = c.get("annualized_vol", 0) * 100

        # Boost leveraged ETFs
        leverage = c.get("leverage", "1x")
        if leverage == "3x":
            score += 30
        elif leverage == "2x":
            score += 15

        # Boost if high O/I
        oi = c.get("total_oi") or 0
        if oi > 10000:
            score += 20
        elif oi > 1000:
            score += 10

        scored.append((score, c))

    scored.sort(key=lambda x: x[0], reverse=True)

    # Take top N
    selected = [c for _, c in scored[:MAX_WATCHLIST]]

    return selected


def write_watchlist(candidates: list[dict]):
    """Write the watchlist as operator_overrides.json for the brain."""
    overrides = []
    for i, c in enumerate(candidates):
        overrides.append({
            "id": f"premarket-{i + 1}",
            "ticker": c["symbol"],
            "side_bias": "both",    # Pivot mode: trade both calls and puts
            "expiry": "",
            "thesis": f"Premarket scan: vol={c.get('annualized_vol', 0)*100:.0f}% {c.get('leverage', '1x')} lev",
            "priority": 90 - i,
            "pinned": True,
            "lane": "override",
        })

    payload = {"overrides": overrides}
    WATCHLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    WATCHLIST_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    symbols = [c["symbol"] for c in candidates]
    print(f"\n[LAUNCHER] Watchlist set: {', '.join(symbols)}")
    print(f"[LAUNCHER] Written to {WATCHLIST_PATH}")

    return symbols


def launch_bot():
    """Launch the Tauri dev server."""
    print(f"\n[LAUNCHER] Starting Athena bot at {datetime.now().strftime('%H:%M:%S')}...")
    print(f"[LAUNCHER] Project: {PROJECT_ROOT}")
    print(f"[LAUNCHER] Running: npm run tauri dev")
    print("=" * 60)

    try:
        # Launch tauri dev (this blocks — the bot runs until you close it)
        process = subprocess.Popen(
            ["npm", "run", "tauri", "dev"],
            cwd=str(PROJECT_ROOT),
            shell=True,
        )
        print(f"[LAUNCHER] Bot started (PID: {process.pid})")
        print("[LAUNCHER] The bot is running. Press Ctrl+C to stop.")

        # Wait for it
        process.wait()
    except KeyboardInterrupt:
        print("\n[LAUNCHER] Shutting down...")
        process.terminate()
    except Exception as e:
        print(f"[LAUNCHER] Failed to launch bot: {e}")


def countdown_to(target: datetime, label: str):
    """Show a countdown timer to a target time."""
    while datetime.now() < target:
        remaining = target - datetime.now()
        mins = int(remaining.total_seconds() // 60)
        secs = int(remaining.total_seconds() % 60)
        print(f"\r[LAUNCHER] {label} in {mins:02d}:{secs:02d}  ", end="", flush=True)
        time.sleep(1)
    print()


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Athena Auto-Launcher")
    parser.add_argument("--scan-only", action="store_true",
                        help="Only run scanner, don't launch bot")
    parser.add_argument("--launch-now", action="store_true",
                        help="Skip scanner, launch bot immediately")
    parser.add_argument("--max-tickers", type=int, default=6,
                        help="Max tickers in watchlist (default: 6)")
    parser.add_argument("--no-wait", action="store_true",
                        help="Don't wait for market open, launch after scan")
    args = parser.parse_args()

    max_tickers = args.max_tickers

    times = get_market_times()
    now = datetime.now()

    print("=" * 60)
    print("  ATHENA AUTO-LAUNCHER")
    print(f"  Current time:    {now.strftime('%H:%M:%S')}")
    print(f"  Scanner end:     {times['scan_end'].strftime('%H:%M')}")
    print(f"  Watchlist set:   {times['watchlist_set'].strftime('%H:%M')}")
    print(f"  Bot start:       {times['bot_start'].strftime('%H:%M')}")
    print(f"  Max budget:      $2,500 (margin mode)")
    print(f"  Max tickers:     {max_tickers}")
    print("=" * 60)

    if args.launch_now:
        launch_bot()
        return

    # ── Premarket Scanning Phase ─────────────────────────────────
    all_candidates = []
    best_candidates = []
    scan_count = 0

    while True:
        now = datetime.now()

        # Stop scanning at 9:25 AM
        if now >= times["scan_end"]:
            print(f"\n[LAUNCHER] Scanning complete at {now.strftime('%H:%M')}.")
            break

        # Run scanner
        candidates = run_scanner()
        scan_count += 1

        if candidates:
            all_candidates = candidates  # Latest scan replaces previous
            best_candidates = build_watchlist(candidates)

            print(f"[LAUNCHER] Scan #{scan_count} — Top picks:")
            for c in best_candidates[:5]:
                print(
                    f"    {c['symbol']:<8} vol={c.get('annualized_vol', 0)*100:.0f}% "
                    f"price=${c.get('last_price', 0):.2f} {c.get('leverage', '1x')}"
                )

        if args.scan_only and scan_count >= 1:
            break

        # Wait for next scan interval
        next_scan = now + timedelta(minutes=SCAN_INTERVAL_MIN)
        if next_scan >= times["scan_end"]:
            break

        mins_to_wait = SCAN_INTERVAL_MIN
        print(f"[LAUNCHER] Next scan in {mins_to_wait} minutes...")
        time.sleep(SCAN_INTERVAL_MIN * 60)

    # ── Set Watchlist ────────────────────────────────────────────
    if best_candidates:
        symbols = write_watchlist(best_candidates)
    else:
        print("[LAUNCHER] No candidates found. Using existing watchlist.")

    if args.scan_only:
        print("[LAUNCHER] Scan-only mode — exiting.")
        return

    # ── Wait for 9:35 AM and Launch ──────────────────────────────
    now = datetime.now()
    if now < times["bot_start"] and not args.no_wait:
        countdown_to(times["bot_start"], "Bot launch")

    launch_bot()


if __name__ == "__main__":
    main()
