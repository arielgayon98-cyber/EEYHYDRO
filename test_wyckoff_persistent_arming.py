"""Focused regression tests for Wyckoff setup persistence and invalidation."""
import app


def test_long_setup_invalidates_only_below_support():
    armed = {"setup": {"support": 100.0}}
    assert not app._armed_setup_invalidated(armed, [{"close": 100.0}], "LONG")
    assert not app._armed_setup_invalidated(armed, [{"close": 100.1}], "LONG")
    assert app._armed_setup_invalidated(armed, [{"close": 99.9}], "LONG")


def test_short_setup_invalidates_only_above_resistance():
    armed = {"setup": {"resistance": 110.0}}
    assert not app._armed_setup_invalidated(armed, [{"close": 110.0}], "SHORT")
    assert not app._armed_setup_invalidated(armed, [{"close": 109.9}], "SHORT")
    assert app._armed_setup_invalidated(armed, [{"close": 110.1}], "SHORT")
