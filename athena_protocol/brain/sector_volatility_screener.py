import argparse
import json
import math
import re
from dataclasses import asdict, dataclass
from typing import Any

import pandas as pd
import yfinance as yf
from yfinance import EquityQuery

SECTOR_KEYS = [
    "basic-materials",
    "communication-services",
    "consumer-cyclical",
    "consumer-defensive",
    "energy",
    "financial-services",
    "healthcare",
    "industrials",
    "real-estate",
    "technology",
    "utilities",
]

ALLOWED_EXCHANGES = ["NMS", "NGM", "NYQ", "ASE", "PCX", "BTS"]
COMMON_EQUITY_RE = re.compile(r"^[A-Z]{1,5}$")


@dataclass
class SectorScore:
    sector_key: str
    sector_name: str
    sector_symbol: str
    volatility: float


@dataclass
class EquityCandidate:
    symbol: str
    sector_key: str
    sector_name: str
    volatility: float
    relative_volume: float
    market_cap: float
    last_price: float
    last_volume: float
    average_volume: float
    exchange: str


@dataclass
class SectorCandidates:
    sector: SectorScore
    candidates: list[dict[str, Any]]


def annualized_volatility(close_series: pd.Series, lookback_days: int) -> float:
    prices = pd.to_numeric(close_series, errors="coerce").dropna()
    if len(prices) < max(lookback_days, 5):
        return 0.0

    returns = prices.pct_change().dropna().tail(lookback_days)
    if len(returns) < 2:
        return 0.0

    return float(returns.std(ddof=0) * math.sqrt(252))


def download_close_history(symbols: list[str], period: str = "3mo") -> pd.DataFrame:
    data = yf.download(
        " ".join(symbols),
        period=period,
        interval="1d",
        auto_adjust=False,
        progress=False,
        threads=True,
    )

    if isinstance(data.columns, pd.MultiIndex):
        return data["Close"]

    return pd.DataFrame({symbols[0]: data["Close"]})


def load_sector_scores(lookback_days: int) -> list[SectorScore]:
    sector_objects = [yf.Sector(key) for key in SECTOR_KEYS]
    symbols = [sector.symbol for sector in sector_objects]
    closes = download_close_history(symbols)

    scores = []
    for sector in sector_objects:
        symbol = sector.symbol
        if symbol not in closes.columns:
            continue

        scores.append(
            SectorScore(
                sector_key=sector.key,
                sector_name=sector.name,
                sector_symbol=symbol,
                volatility=annualized_volatility(closes[symbol], lookback_days),
            )
        )

    return sorted(scores, key=lambda score: score.volatility, reverse=True)


def build_sector_query(sector_name: str) -> EquityQuery:
    return EquityQuery(
        "and",
        [
            EquityQuery("eq", ["region", "us"]),
            EquityQuery("eq", ["sector", sector_name]),
            EquityQuery("is-in", ["exchange", *ALLOWED_EXCHANGES]),
        ],
    )


def fetch_sector_quotes(sector_name: str, max_symbols: int) -> list[dict[str, Any]]:
    quotes: list[dict[str, Any]] = []
    query = build_sector_query(sector_name)

    offset = 0
    page_size = min(250, max_symbols)
    while len(quotes) < max_symbols:
        page = yf.screen(query, size=page_size, offset=offset)
        page_quotes = page.get("quotes", [])
        if not page_quotes:
            break

        quotes.extend(page_quotes)
        offset += len(page_quotes)
        if len(page_quotes) < page_size:
            break

    return quotes[:max_symbols]


def screen_sector(
    sector_score: SectorScore,
    lookback_days: int = 20,
    min_relative_volume: float = 1.5,
    min_market_cap: float = 250_000_000,
    max_symbols: int = 250,
) -> tuple[SectorScore, list[EquityCandidate]]:
    sector_name = sector_score.sector_name
    sector_quotes = fetch_sector_quotes(sector_name, max_symbols=max_symbols)
    symbols = [str(quote.get("symbol", "")).upper() for quote in sector_quotes if quote.get("symbol")]
    if not symbols:
        return sector_score, []

    closes = download_close_history(symbols)
    quotes_by_symbol = {
        str(quote.get("symbol", "")).upper(): quote for quote in sector_quotes if quote.get("symbol")
    }

    candidates: list[EquityCandidate] = []
    for symbol in symbols:
        if not COMMON_EQUITY_RE.fullmatch(symbol):
            continue

        quote = quotes_by_symbol.get(symbol)
        if not quote:
            continue

        exchange = str(quote.get("exchange", "")).upper()
        if exchange not in set(ALLOWED_EXCHANGES):
            continue

        market_cap = float(quote.get("marketCap") or 0)
        if market_cap < min_market_cap:
            continue

        last_volume = float(quote.get("regularMarketVolume") or 0)
        average_volume = float(quote.get("averageDailyVolume3Month") or 0)
        if average_volume <= 0:
            continue

        relative_volume = last_volume / average_volume
        if relative_volume < min_relative_volume:
            continue

        if symbol not in closes.columns:
            continue

        volatility = annualized_volatility(closes[symbol], lookback_days)
        if volatility <= 0:
            continue

        close_values = pd.to_numeric(closes[symbol], errors="coerce").dropna()
        if close_values.empty:
            continue

        last_price = float(close_values.iloc[-1])
        candidates.append(
            EquityCandidate(
                symbol=symbol,
                sector_key=sector_score.sector_key,
                sector_name=sector_name,
                volatility=volatility,
                relative_volume=relative_volume,
                market_cap=market_cap,
                last_price=last_price,
                last_volume=last_volume,
                average_volume=average_volume,
                exchange=exchange,
            )
        )

    candidates.sort(
        key=lambda item: (
            item.volatility,
            item.relative_volume,
            item.market_cap,
        ),
        reverse=True,
    )

    return sector_score, candidates


def run_sector_volatility_screener(
    lookback_days: int = 20,
    min_relative_volume: float = 1.5,
    min_market_cap: float = 200_000_000,
    max_symbols: int = 250,
    top_n: int = 15,
    top_sectors: int = 3,
) -> dict[str, Any]:
    sector_scores = load_sector_scores(lookback_days)
    if not sector_scores:
        raise RuntimeError("No sector scores returned")

    selected_sectors = sector_scores[: max(1, top_sectors)]
    all_candidates: list[EquityCandidate] = []
    sector_candidate_groups: list[dict[str, Any]] = []

    for sector_score in selected_sectors:
        sector_result, candidates = screen_sector(
            sector_score=sector_score,
            lookback_days=lookback_days,
            min_relative_volume=min_relative_volume,
            min_market_cap=min_market_cap,
            max_symbols=max_symbols,
        )
        all_candidates.extend(candidates)
        sector_candidate_groups.append(
            {
                "sector": asdict(sector_result),
                "candidate_count": len(candidates),
                "candidates": [asdict(candidate) for candidate in candidates[:top_n]],
            }
        )

    all_candidates.sort(
        key=lambda item: (
            item.volatility,
            item.relative_volume,
            item.market_cap,
        ),
        reverse=True,
    )

    winning_sector = selected_sectors[0]

    return {
        "selected_sector": asdict(winning_sector),
        "selected_sectors": [asdict(score) for score in selected_sectors],
        "sector_rankings": [asdict(score) for score in sector_scores],
        "sector_candidates": sector_candidate_groups,
        "candidates": [asdict(candidate) for candidate in all_candidates[:top_n]],
        "qualified_candidate_count": len(all_candidates),
        "settings": {
            "lookback_days": lookback_days,
            "min_relative_volume": min_relative_volume,
            "min_market_cap": min_market_cap,
            "max_symbols": max_symbols,
            "top_n": top_n,
            "top_sectors": top_sectors,
        },
    }


def format_market_cap(value: float) -> str:
    if value >= 1_000_000_000:
        return f"${value / 1_000_000_000:.2f}B"
    return f"${value / 1_000_000:.2f}M"


def print_report(result: dict[str, Any]) -> None:
    selected_sectors = result.get("selected_sectors", [])
    print(
        "[SCREENER] Selected sectors: "
        + ", ".join(
            f"{sector['sector_name']} ({sector['sector_symbol']}) vol={sector['volatility']:.4f}"
            for sector in selected_sectors
        )
    )
    print("[SCREENER] Top combined candidates:")
    for candidate in result["candidates"]:
        print(
            f"  {candidate['symbol']:>6} | "
            f"vol={candidate['volatility']:.4f} | "
            f"rv={candidate['relative_volume']:.2f}x | "
            f"mcap={format_market_cap(candidate['market_cap'])} | "
            f"px=${candidate['last_price']:.2f} | "
            f"exch={candidate['exchange']}"
        )


def parse_args():
    parser = argparse.ArgumentParser(description="Sector-first volatility screener")
    parser.add_argument("--lookback-days", type=int, default=20)
    parser.add_argument("--min-relative-volume", type=float, default=1.5)
    parser.add_argument("--min-market-cap", type=float, default=200_000_000)
    parser.add_argument("--max-symbols", type=int, default=250)
    parser.add_argument("--top-n", type=int, default=15)
    parser.add_argument("--top-sectors", type=int, default=3)
    parser.add_argument("--json", action="store_true")
    return parser.parse_args()


def main():
    args = parse_args()
    result = run_sector_volatility_screener(
        lookback_days=args.lookback_days,
        min_relative_volume=args.min_relative_volume,
        min_market_cap=args.min_market_cap,
        max_symbols=args.max_symbols,
        top_n=args.top_n,
        top_sectors=args.top_sectors,
    )

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print_report(result)


if __name__ == "__main__":
    main()
