"""
lib/regime_types.py — canonical regime enums and data structures.

Re-exports the regime types that are already defined in the codebase:
  - RegimeState (from regime_classifier.py) — local VIX regime
  - IntlRegime  (from intl_regime_profile.py) — international cross-asset regime
  - TradingProfile (from intl_regime_profile.py) — profile overlay the brain consumes

This module does NOT redefine them.  The authoritative definitions stay in
their original homes (regime_classifier.py owns RegimeState, intl_regime_profile.py
owns IntlRegime + TradingProfile).  This module provides a single import point
so other modules don't need to know which file defines which type.

Usage:
    from lib.regime_types import RegimeState, IntlRegime, TradingProfile

    if regime == RegimeState.RISK_ON: ...
    if intl == IntlRegime.GLOBAL_STRESS: ...

Why re-export instead of redefine:
  - regime_classifier.py and intl_regime_profile.py are live modules with
    complex logic (thresholds, hysteresis, serialization).  Moving the enums
    out of them would require touching those live files in ways that risk
    breaking the import chain.
  - Re-exporting is zero-risk: if this module is never imported, nothing changes.
    If it is imported, it returns the exact same objects the original modules use.
"""

from __future__ import annotations

# Local VIX regime — 4 states (RISK_ON, RISK_OFF, STRESS, BACKWARDATION)
from regime_classifier import RegimeState, RegimeThresholds

# International cross-asset regime — 9 states (GLOBAL_RISK_ON → GLOBAL_STRESS)
from intl_regime_profile import (
    IntlRegime,
    TradingProfile,
    rank as intl_rank,
    describe as intl_describe,
    PROFILE_MIRROR_PATH,
)

__all__ = [
    "RegimeState",
    "RegimeThresholds",
    "IntlRegime",
    "TradingProfile",
    "intl_rank",
    "intl_describe",
    "PROFILE_MIRROR_PATH",
]
