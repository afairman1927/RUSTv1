"""
Public.com Data Scraper (SCAFFOLD)
==================================

Some Public.com endpoints return data that isn't cleanly exposed via
Alpaca (e.g. Public-specific fractional pricing, order-book depth for
retail liquidity, IPO round-lot allocations). This module wraps those
calls behind the same rate limiter as PublicComClient.

Every request costs 1 token from the shared limiter. NEVER spin up a
second limiter for scraping — that would double the effective rate.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from ..execution.public_client import PublicComClient

logger = logging.getLogger("blaze.public_scraper")


class PublicComDataScraper:
    """
    Read-only scraper for Public.com data that isn't available via
    the standard brokerage endpoints. Shares the rate limiter with
    the order client — cross-usage stays under 10 req/sec.

    Every method below is a STUB. Fill in real paths + response parsers
    as you identify the endpoints.
    """

    def __init__(self, client: PublicComClient):
        self.client = client

    def market_depth(self, symbol: str) -> Optional[Dict[str, Any]]:
        """TODO(endpoint): Public.com order-book depth for retail liquidity."""
        try:
            return self.client.get(f"/v1/marketdata/depth/{symbol}")
        except Exception as e:
            logger.warning(f"[scraper] market_depth({symbol}) failed: {e}")
            return None

    def fractional_price(self, symbol: str, dollar_amount: float) -> Optional[Dict[str, Any]]:
        """TODO(endpoint): quote a fractional-share price for a $ amount."""
        try:
            return self.client.get(
                f"/v1/marketdata/fractional/{symbol}",
                params={"dollar_amount": dollar_amount},
            )
        except Exception as e:
            logger.warning(f"[scraper] fractional_price failed: {e}")
            return None

    def social_sentiment(self, symbol: str) -> Optional[Dict[str, Any]]:
        """TODO(endpoint): Public.com's own social sentiment feed if available."""
        try:
            return self.client.get(f"/v1/social/sentiment/{symbol}")
        except Exception as e:
            logger.warning(f"[scraper] social_sentiment failed: {e}")
            return None
