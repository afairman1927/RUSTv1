"""
Tests for lib/regime_types.py — canonical regime re-exports.

These verify that the re-export module correctly exposes the regime types
defined in their authoritative homes (regime_classifier.py, intl_regime_profile.py).
"""

from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from lib.regime_types import (
    RegimeState,
    IntlRegime,
    TradingProfile,
    intl_rank,
    intl_describe,
)


class TestRegimeState:
    def test_all_values_present(self):
        expected = {"RISK_ON", "RISK_OFF", "STRESS", "BACKWARDATION"}
        actual = {r.value for r in RegimeState}
        assert actual == expected

    def test_string_round_trip(self):
        for r in RegimeState:
            assert RegimeState(r.value) is r


class TestIntlRegime:
    def test_all_values_present(self):
        expected = {
            "GLOBAL_RISK_ON", "US_LEADERSHIP", "GLOBAL_DECOUPLE",
            "RECOVERY_RALLY", "USD_STRESS", "FLIGHT_TO_QUALITY",
            "CORRELATION_BREAK", "GLOBAL_STRESS", "UNKNOWN",
        }
        actual = {r.value for r in IntlRegime}
        assert actual == expected

    def test_stress_ranking_order(self):
        """GLOBAL_RISK_ON should be least stressed, GLOBAL_STRESS most."""
        assert intl_rank(IntlRegime.GLOBAL_RISK_ON) < intl_rank(IntlRegime.GLOBAL_STRESS)
        assert intl_rank(IntlRegime.US_LEADERSHIP) < intl_rank(IntlRegime.USD_STRESS)

    def test_describe_returns_string(self):
        for r in IntlRegime:
            desc = intl_describe(r)
            assert isinstance(desc, str)
            assert len(desc) > 0


class TestTradingProfile:
    def test_default_values(self):
        p = TradingProfile()
        assert p.bb_std_multiplier_scale == 1.0
        assert p.position_size_mult == 1.0
        assert p.enable_trading is True
        assert p.allowed_sides == ["CALL", "PUT"]

    def test_round_trip_serialization(self):
        p = TradingProfile(
            bb_std_multiplier_scale=1.3,
            position_size_mult=0.5,
            enable_trading=False,
            note="stress override",
        )
        d = p.to_dict()
        p2 = TradingProfile.from_dict(d)
        assert p2.bb_std_multiplier_scale == 1.3
        assert p2.position_size_mult == 0.5
        assert p2.enable_trading is False
        assert p2.note == "stress override"

    def test_from_dict_forward_compatible(self):
        """Extra keys in the dict should not crash deserialization."""
        d = {"bb_std_multiplier_scale": 2.0, "future_field": "ignored"}
        p = TradingProfile.from_dict(d)
        assert p.bb_std_multiplier_scale == 2.0

    def test_from_dict_missing_keys_use_defaults(self):
        """Missing keys should use TradingProfile defaults."""
        p = TradingProfile.from_dict({})
        assert p.bb_std_multiplier_scale == 1.0
        assert p.enable_trading is True
