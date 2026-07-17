"""
BLAZE Configuration
===================

Central config for BLAZE. Loads credentials from .env at repo root.

Required environment variables (put in `.env` at repo root — matches the
naming convention already used by your Public.com sniper):

    ALPACA_API_KEY          - Alpaca API key (paper or live)
    ALPACA_SECRET_KEY       - Alpaca API secret
    ALPACA_ENDPOINT         - Alpaca base URL (defaults to paper)
    ALPACA_DATA_FEED        - "iex" (free) or "sip" (paid)
    PUBLIC_API_SECRET_KEY   - Public.com brokerage secret (60-min tokens)
    PUBLIC_ACCOUNT_ID       - Public.com account identifier

Optional / legacy fallbacks:
    ALPACA_API_KEY_ID       - fallback name for ALPACA_API_KEY
    ALPACA_API_SECRET_KEY   - fallback for ALPACA_SECRET_KEY
    ALPACA_BASE_URL         - fallback for ALPACA_ENDPOINT
    PUBLIC_API_KEY          - fallback for PUBLIC_API_SECRET_KEY
    PUBLIC_COM_BASE_URL     - Public.com base URL override
    BLAZE_RATE_OVERRIDE=1   - GME-emergency override (bypasses 10 req/sec)
    BLAZE_LOG_LEVEL         - Log level (DEBUG/INFO/WARNING/ERROR)
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

from dotenv import load_dotenv, find_dotenv

# REPO_ROOT: three levels up from this file
# (blaze/ -> athena_protocol/ -> repo root)
REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _locate_env() -> Path:
    """
    Load .env from the first location that exists, in priority order:
      1. Explicit BLAZE_ENV_FILE env var (absolute path override)
      2. REPO_ROOT/.env   (walks up from this file — worktree or main repo)
      3. python-dotenv's find_dotenv() walking up from CWD
      4. THE PUB/.env     (parent of RUSTv1 — where the sniper's creds live)
    Returns the path actually loaded, or a synthetic Path if nothing found.
    """
    explicit = os.environ.get("BLAZE_ENV_FILE")
    if explicit and Path(explicit).is_file():
        load_dotenv(explicit, override=False)
        return Path(explicit)

    local_env = REPO_ROOT / ".env"
    if local_env.is_file():
        load_dotenv(local_env, override=False)
        return local_env

    walked = find_dotenv(usecwd=True)
    if walked:
        load_dotenv(walked, override=False)
        return Path(walked)

    # Fallback: parent of the RUSTv1 repo — matches the standalone sniper's
    # convention (THE PUB/.env holds shared Public.com + Alpaca keys).
    parent_env = REPO_ROOT.parent / ".env"
    if parent_env.is_file():
        load_dotenv(parent_env, override=False)
        return parent_env

    return local_env  # not found; return canonical path for error msgs


ENV_FILE_LOADED = _locate_env()


def _env_first(*names: str, default: str = "") -> str:
    """Return the first non-empty env var among `names`, else `default`."""
    for n in names:
        val = os.getenv(n)
        if val:
            return val
    return default


@dataclass
class AlpacaConfig:
    """
    Alpaca API credentials + endpoints. Reads env vars matching the
    existing repo convention, with fallbacks to alternate names so this
    works regardless of which naming the user's .env uses.
    """

    api_key: str = field(
        default_factory=lambda: _env_first("ALPACA_API_KEY", "ALPACA_API_KEY_ID")
    )
    api_secret: str = field(
        default_factory=lambda: _env_first("ALPACA_SECRET_KEY", "ALPACA_API_SECRET_KEY")
    )
    base_url: str = field(
        default_factory=lambda: _env_first(
            "ALPACA_ENDPOINT",
            "ALPACA_BASE_URL",
            default="https://paper-api.alpaca.markets",
        )
    )
    data_feed: str = field(
        default_factory=lambda: os.getenv("ALPACA_DATA_FEED", "iex")
    )
    stream_url: str = "wss://stream.data.alpaca.markets/v2/iex"

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_secret)


@dataclass
class PublicComConfig:
    """
    Public.com brokerage credentials + rate limit spec.

    Matches the naming convention used by the standalone sniper at
    C:\\Users\\afair\\THE PUB\\PUBLIC_BOT_ATHENA\\public_client.py so the
    same .env works for both.
    """

    api_key: str = field(
        default_factory=lambda: _env_first("PUBLIC_API_SECRET_KEY", "PUBLIC_API_KEY")
    )
    account_id: str = field(
        default_factory=lambda: os.getenv("PUBLIC_ACCOUNT_ID", "")
    )
    base_url: str = field(
        default_factory=lambda: os.getenv("PUBLIC_COM_BASE_URL", "https://api.public.com")
    )

    # Rate limiter spec (10 req/sec is the HARD ceiling, non-negotiable)
    rate_limit_hz: float = 10.0
    rate_limit_capacity: int = 10

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.account_id)


@dataclass
class BlazeConfig:
    """Top-level BLAZE configuration."""

    alpaca: AlpacaConfig = field(default_factory=AlpacaConfig)
    public_com: PublicComConfig = field(default_factory=PublicComConfig)

    # Product universe: leveraged/inverse ETFs IBKR restricts
    universe: List[str] = field(
        default_factory=lambda: [
            # Long leveraged equity
            "TQQQ",  # 3x QQQ
            "SPXL",  # 3x SPX
            "SOXL",  # 3x semiconductors
            "TNA",   # 3x small caps
            # Short leveraged equity
            "SQQQ",  # -3x QQQ
            "SPXS",  # -3x SPX
            "SOXS",  # -3x semiconductors
            "TZA",   # -3x small caps
            # VIX-linked
            "UVXY",  # 1.5x VIX short-term
            "VIXY",  # 1x VIX short-term
            "SVXY",  # -0.5x VIX short-term
        ]
    )

    # Brain loop cadence (seconds between signal evaluations)
    signal_loop_sec: float = 5.0

    # Health check daemon cadence
    health_check_sec: float = 10.0

    # Where the brain writes its live heartbeat (for the monitor)
    heartbeat_path: Path = field(default_factory=lambda: REPO_ROOT / "blaze_heartbeat.json")

    # Where the brain writes trade records
    trade_journal_path: Path = field(default_factory=lambda: REPO_ROOT / "blaze_trades.json")

    # Where the monitor writes the composite status snapshot
    status_snapshot_path: Path = field(default_factory=lambda: REPO_ROOT / "blaze_status.json")

    # Where the rate limiter writes GME-override audit entries
    rate_override_audit_path: Path = field(
        default_factory=lambda: REPO_ROOT / "blaze_rate_override_audit.jsonl"
    )

    def summary(self) -> dict:
        """Serializable summary (never includes secrets)."""
        return {
            "version": "0.1.0-scaffold",
            "alpaca_configured": self.alpaca.is_configured,
            "public_com_configured": self.public_com.is_configured,
            "universe_size": len(self.universe),
            "universe": self.universe,
            "rate_limit_hz": self.public_com.rate_limit_hz,
            "rate_limit_capacity": self.public_com.rate_limit_capacity,
            "signal_loop_sec": self.signal_loop_sec,
            "repo_root": str(REPO_ROOT),
            "env_file_loaded": str(ENV_FILE_LOADED),
        }


def load_config() -> BlazeConfig:
    """Factory. Returns a fresh BlazeConfig loaded from env."""
    return BlazeConfig()
