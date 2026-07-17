"""
Public.com Brokerage API Client (BLAZE)
========================================

Adapted from your working pattern in
`C:\\Users\\afair\\THE PUB\\PUBLIC_BOT_ATHENA\\public_client.py`.

Public.com's 60-minute token window:
    POST /userapiauthservice/personal/access-tokens
        payload  {"validityInMinutes": 60, "secret": PUBLIC_API_SECRET_KEY}
        response {"accessToken": "..."}
    Bearer token used on every subsequent call.

BLAZE refreshes the token at the 55-minute mark (5-minute safety margin
before Public.com's 60-minute expiry) so we never get caught mid-call
with a stale token.

Differences from the standalone sniper's client:
  * Every HTTP call (including the token exchange) consumes 1 token
    from the shared 10 req/sec rate limiter. This is the whole point
    of BLAZE — the sniper had no rate control.
  * Thread-safe token refresh (lock prevents parallel refreshes).
  * 401 handling: on unexpected auth failure, invalidate & retry once
    (covers the rare case where our clock drifts vs Public.com's).
  * Token status is exposed to the monitoring daemon so the dashboard
    can show "next refresh in N sec".

Env vars:
    PUBLIC_API_SECRET_KEY   (fallback: PUBLIC_API_KEY)
    PUBLIC_ACCOUNT_ID
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from typing import Any, Dict, Optional

import requests

from ..config import PublicComConfig
from .rate_limiter import RateLimiter

logger = logging.getLogger("blaze.public_client")


class PublicComError(Exception):
    """Base for all Public.com API failures (transport, HTTP, business)."""


class PublicComAuthError(PublicComError):
    """Raised when token exchange or auth-header setup fails."""


class PublicComClient:
    """
    Rate-limited, auto-refreshing wrapper for Public.com's brokerage API.
    """

    # Public.com's stated token validity is 60 min. We refresh 5 min early.
    TOKEN_VALIDITY_MINUTES = 60
    TOKEN_REFRESH_MARGIN_SECONDS = 5 * 60

    # Endpoints (from your sniper — proven working)
    AUTH_ENDPOINT = "/userapiauthservice/personal/access-tokens"
    ORDER_ENDPOINT_TMPL = "/userapigateway/trading/{account_id}/order"
    PORTFOLIO_ENDPOINT_TMPL = "/userapigateway/trading/{account_id}/portfolio/v2"

    def __init__(self, config: PublicComConfig, rate_limiter: RateLimiter):
        self.config = config
        self.rate_limiter = rate_limiter
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "BLAZE/0.1.0-scaffold"})

        # Token state
        self._access_token: Optional[str] = None
        self._token_expiry_epoch: float = 0.0
        self._token_lock = threading.Lock()

        # Metrics
        self._last_refresh_epoch: Optional[float] = None
        self._total_refreshes: int = 0
        self._total_refresh_failures: int = 0
        self._total_401_retries: int = 0

    # ---- Token management --------------------------------------------

    def _get_active_token(self) -> str:
        """
        Return a fresh access token, refreshing if the current one is stale.

        Thread-safe: only one thread performs the refresh; the others wait.
        Raises PublicComAuthError on config/refresh failure.
        """
        # Fast path — no locking if the token is still fresh.
        if self._access_token and time.time() < self._token_expiry_epoch:
            return self._access_token

        with self._token_lock:
            # Recheck inside the lock (another thread may have refreshed).
            if self._access_token and time.time() < self._token_expiry_epoch:
                return self._access_token

            if not self.config.api_key:
                raise PublicComAuthError(
                    "PUBLIC_API_SECRET_KEY not set. Add to .env at repo root."
                )

            # Token exchange ALSO costs 1 token from the limiter.
            self.rate_limiter.acquire(tokens=1)

            url = f"{self.config.base_url.rstrip('/')}{self.AUTH_ENDPOINT}"
            payload = {
                "validityInMinutes": self.TOKEN_VALIDITY_MINUTES,
                "secret": self.config.api_key,
            }
            try:
                resp = self.session.post(url, json=payload, timeout=10)
            except requests.RequestException as e:
                self._total_refresh_failures += 1
                raise PublicComAuthError(
                    f"Token refresh transport failure: {e}"
                ) from e

            if not resp.ok:
                self._total_refresh_failures += 1
                raise PublicComAuthError(
                    f"Token refresh failed {resp.status_code}: {resp.text[:400]}"
                )

            try:
                data = resp.json()
            except ValueError as e:
                self._total_refresh_failures += 1
                raise PublicComAuthError(
                    f"Token response not JSON: {resp.text[:200]}"
                ) from e

            token = data.get("accessToken")
            if not token:
                self._total_refresh_failures += 1
                raise PublicComAuthError(
                    f"Token response missing accessToken: keys={list(data.keys())}"
                )

            self._access_token = token
            self._token_expiry_epoch = time.time() + (
                self.TOKEN_VALIDITY_MINUTES * 60 - self.TOKEN_REFRESH_MARGIN_SECONDS
            )
            self._last_refresh_epoch = time.time()
            self._total_refreshes += 1
            logger.info(
                "[public_client] token refreshed; next refresh in %.1f min",
                (self.TOKEN_VALIDITY_MINUTES * 60 - self.TOKEN_REFRESH_MARGIN_SECONDS) / 60.0,
            )
            return token

    def authenticate(self) -> bool:
        """Prime the token cache. Returns True if creds work."""
        if not self.config.is_configured:
            return False
        try:
            self._get_active_token()
            return True
        except PublicComError as e:
            logger.error(f"[public_client] authenticate failed: {e}")
            return False

    def token_status(self) -> Dict[str, Any]:
        """For the monitoring dashboard."""
        now = time.time()
        return {
            "has_token": self._access_token is not None,
            "seconds_until_refresh": round(max(0.0, self._token_expiry_epoch - now), 1),
            "last_refresh_epoch": self._last_refresh_epoch,
            "total_refreshes": self._total_refreshes,
            "total_refresh_failures": self._total_refresh_failures,
            "total_401_retries": self._total_401_retries,
        }

    # ---- Low-level HTTP ----------------------------------------------

    def _authorized_headers(self) -> Dict[str, str]:
        token = self._get_active_token()
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _request(
        self,
        method: str,
        endpoint: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        timeout: float = 10.0,
    ) -> Dict[str, Any]:
        if not self.config.is_configured:
            raise PublicComError(
                "Public.com not configured. Set PUBLIC_API_SECRET_KEY and "
                "PUBLIC_ACCOUNT_ID in .env at repo root."
            )

        headers = self._authorized_headers()
        # Data call: 1 token.
        self.rate_limiter.acquire(tokens=1)

        url = f"{self.config.base_url.rstrip('/')}{endpoint}"
        try:
            resp = self.session.request(
                method=method,
                url=url,
                headers=headers,
                params=params,
                json=json_body,
                timeout=timeout,
            )
        except requests.RequestException as e:
            raise PublicComError(f"HTTP transport failure: {e}") from e

        # 401 -> stale token. Invalidate + one retry with a fresh token.
        if resp.status_code == 401:
            logger.warning(
                "[public_client] 401 from %s; invalidating token and retrying once",
                endpoint,
            )
            self._total_401_retries += 1
            self._access_token = None
            self._token_expiry_epoch = 0.0
            headers = self._authorized_headers()  # forces refresh
            self.rate_limiter.acquire(tokens=1)
            try:
                resp = self.session.request(
                    method=method,
                    url=url,
                    headers=headers,
                    params=params,
                    json=json_body,
                    timeout=timeout,
                )
            except requests.RequestException as e:
                raise PublicComError(
                    f"HTTP transport failure on 401-retry: {e}"
                ) from e

        if not resp.ok:
            raise PublicComError(
                f"Public.com {method} {endpoint} -> {resp.status_code}: {resp.text[:400]}"
            )

        try:
            return resp.json()
        except ValueError:
            # Some Public.com endpoints reportedly return HTML — return the raw
            # text so the scraper layer can parse it.
            return {"raw": resp.text}

    # ---- Public API (matches your sniper's shape) --------------------

    def ping(self) -> Dict[str, Any]:
        """
        Health check. Fetches portfolio (the cheapest read endpoint).
        Consumes 1 token — plus 1 for the token refresh if it happens.
        """
        return self.get_portfolio()

    def get_portfolio(self) -> Dict[str, Any]:
        """GET portfolio/v2. Positions, cash, buying power."""
        endpoint = self.PORTFOLIO_ENDPOINT_TMPL.format(
            account_id=self.config.account_id
        )
        return self._request("GET", endpoint)

    def get_account(self) -> Dict[str, Any]:
        """Alias for get_portfolio (matches the athena_api naming)."""
        return self.get_portfolio()

    def place_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        limit_price: Optional[float] = None,
        time_in_force: str = "DAY",
        instrument_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Place an order matching Public.com's schema.

        Auto-detects EQUITY vs OPTION from symbol length (OSI strings > 10
        chars are options). For OPTIONs sets openCloseIndicator = OPEN (BUY)
        or CLOSE (SELL). Override via instrument_type kwarg.
        """
        side_upper = side.upper()
        if instrument_type is None:
            instrument_type = "OPTION" if len(str(symbol)) > 10 else "EQUITY"

        payload: Dict[str, Any] = {
            "orderId": str(uuid.uuid4()),
            "instrument": {
                "symbol": str(symbol),
                "type": instrument_type,
            },
            "orderSide": side_upper,
            "quantity": str(quantity),
            "expiration": {"timeInForce": time_in_force},
        }

        if instrument_type == "OPTION":
            payload["openCloseIndicator"] = "OPEN" if side_upper == "BUY" else "CLOSE"

        if limit_price is not None:
            payload["orderType"] = "LIMIT"
            payload["limitPrice"] = str(limit_price)
        else:
            payload["orderType"] = "MARKET"

        endpoint = self.ORDER_ENDPOINT_TMPL.format(
            account_id=self.config.account_id
        )
        return self._request("POST", endpoint, json_body=payload)

    def place_market_order(
        self, symbol: str, side: str, quantity: float, time_in_force: str = "DAY"
    ) -> Dict[str, Any]:
        """Convenience wrapper — market order."""
        return self.place_order(
            symbol=symbol, side=side, quantity=quantity,
            limit_price=None, time_in_force=time_in_force,
        )

    def place_limit_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        limit_price: float,
        time_in_force: str = "DAY",
    ) -> Dict[str, Any]:
        """Convenience wrapper — limit order."""
        return self.place_order(
            symbol=symbol, side=side, quantity=quantity,
            limit_price=limit_price, time_in_force=time_in_force,
        )

    # ---- Public request helpers (for scraper/monitor) -----------------

    def get(self, endpoint: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self._request("GET", endpoint, params=params)

    def post(self, endpoint: str, json_body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self._request("POST", endpoint, json_body=json_body)
