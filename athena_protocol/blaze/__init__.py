"""
BLAZE - Brain Logic Automated Zenith Execution
================================================

Parallel brain to Athena, targeted at Public.com brokerage for products
that IBKR restricts (leveraged ETFs like TQQQ/SPXL/SOXL and inverse VIX
products like SVXY/UVXY/VIXY).

Data source: Alpaca API (real-time bars + quotes)
Data fallback: Public.com HTTP responses (requires parsing)
Execution: Public.com Brokerage API
Rate limit: 10 requests/second HARD CEILING with GME-scale override

Not to be confused with Athena (VIX mean-reversion, IBKR-only).
Athena's instrument constraints (NO leveraged ETFs) do NOT apply to BLAZE.
"""

__version__ = "0.1.0-scaffold"
__acronym__ = "Brain Logic Automated Zenith Execution"
