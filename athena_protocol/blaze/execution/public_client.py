"""
Public.com Brokerage API Client (SCAFFOLD)
==========================================

Every outbound HTTP call routes through the RateLimiter — that's the
non-negotiable rule. Endpoints and payload shapes are STUBS: fill in
the actual URLs and request/response schemas once the Public.com API
docs are available.

TODO(creds): populate config with real PUBLIC_COM_API_KEY / PUBLIC_COM_ACCOUNT_ID
TODO(endpoints): replace stub URLs with real Public.com endpoints
TODO(auth): confirm auth scheme (Bearer token? HMAC? mTLS?)
TODO(parsing): Public.com responses reportedly need heavy parsing —
    add response-normalization helpers once the shapes are known
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

import requests

from ..config import PublicComConfig
from .rate_limiter import RateLimiter

logger = logging.getLogger("blaze.public_client")


class PublicComError(Exception):
    """Raised for any non-2xx response from Public.com."""


class PublicComClient:
    """
    Thin HTTP wrapper for Public.com's brokerage API.

    All requests pass through the rate limiter. A single call consumes
    exactly one token. Bulk operations should chunk into individual
    rate-limited calls rather than trying to sneak by.
    """

    def __init__(self, config: PublicComConfig, rate_limiter: RateLimiter):
        self.config = config
        self.rate_limiter = rate_limiter
        self.session = requests.Session()
        # TODO(auth): confirm header name & format with Public.com docs.
        # Placeholder assumes Bearer token — adjust when docs land.
        if config.api_key:
            self.session.headers.update({
                "Authorization": f"Bearer {config.api_key}",
                "Accept": "application/json",
                "User-Agent": "BLAZE/0.1.0-scaffold",
            })

    # ---- Low-level ----------------------------------------------------

    def _request(
        self,
        method: str,
        endpoint: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        timeout: float = 10.0,
    ) -> Dict[str, Any]:
        """Rate-limited HTTP call. One call = one token."""
        if not self.config.is_configured:
            raise PublicComError(
                "Public.com not configured. Set PUBLIC_COM_API_KEY and "
                "PUBLIC_COM_ACCOUNT_ID in .env at repo root."
            )

        # Blocks if the bucket is empty. NEVER exceeds 10 req/sec (except
        # under explicit human override, which is logged).
        self.rate_limiter.acquire(tokens=1)

        url = f"{self.config.base_url.rstrip('/')}{endpoint}"
        try:
            resp = self.session.request(
                method=method,
                url=url,
                params=params,
                json=json_body,
                timeout=timeout,
            )
        except requests.RequestException as e:
            raise PublicComError(f"HTTP transport failure: {e}") from e

        if not resp.ok:
            raise PublicComError(
                f"Public.com {method} {endpoint} -> {resp.status_code}: {resp.text[:400]}"
            )
        try:
            return resp.json()
        except ValueError:
            # TODO(parsing): some Public.com endpoints reportedly return HTML —
            # add per-endpoint parsers as they're identified.
            return {"raw": resp.text}

    # ---- Public API (STUBS) -------------------------------------------

    def ping(self) -> Dict[str, Any]:
        """Health-check call. Uses 1 token."""
        # TODO(endpoint): confirm actual health endpoint.
        return self._request("GET", "/v1/ping")

    def get_account(self) -> Dict[str, Any]:
        """Fetch account summary (buying power, cash, positions)."""
        # TODO(endpoint): confirm real endpoint.
        return self._request(
            "GET", f"/v1/accounts/{self.config.account_id}"
        )

    def get_positions(self) -> Dict[str, Any]:
        # TODO(endpoint)
        return self._request(
            "GET", f"/v1/accounts/{self.config.account_id}/positions"
        )

    def get_quote(self, symbol: str) -> Dict[str, Any]:
        """Fetch a single quote. Prefer Alpaca for streaming quotes."""
        # TODO(endpoint)
        return self._request("GET", f"/v1/marketdata/quotes/{symbol}")

    def place_market_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        time_in_force: str = "day",
    ) -> Dict[str, Any]:
        """Submit a market order. Returns Public.com's order response."""
        # TODO(endpoint / payload): confirm real order-placement shape.
        payload = {
            "account_id": self.config.account_id,
            "symbol": symbol,
            "side": side.lower(),  # "buy" or "sell"
            "quantity": quantity,
            "order_type": "market",
            "time_in_force": time_in_force,
        }
        return self._request("POST", "/v1/orders", json_body=payload)

    def place_limit_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        limit_price: float,
        time_in_force: str = "day",
    ) -> Dict[str, Any]:
        """Submit a limit order."""
        payload = {
            "account_id": self.config.account_id,
            "symbol": symbol,
            "side": side.lower(),
            "quantity": quantity,
            "order_type": "limit",
            "limit_price": limit_price,
            "time_in_force": time_in_force,
        }
        return self._request("POST", "/v1/orders", json_body=payload)

    def cancel_order(self, order_id: str) -> Dict[str, Any]:
        return self._request(
            "DELETE", f"/v1/orders/{order_id}"
        )

    def get_order(self, order_id: str) -> Dict[str, Any]:
        return self._request(
            "GET", f"/v1/orders/{order_id}"
        )

    # ---- Public request helpers (for scrapers, monitors, etc.) --------

    def get(self, endpoint: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Rate-limited GET. Use this from adjacent modules (e.g. scraper)."""
        return self._request("GET", endpoint, params=params)

    def post(self, endpoint: str, json_body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Rate-limited POST."""
        return self._request("POST", endpoint, json_body=json_body)
