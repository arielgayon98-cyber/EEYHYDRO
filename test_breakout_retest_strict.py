"""Breakout + retest must be strict: real close beyond the level, tight retest, expiry, no stale/at-level entries."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("DB_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "test_breakout_strict.db"))
import app  # noqa: E402

app.setup_tf = lambda: "Min15"      # no DB lookup needed for the pure helpers


def cd(t, o, h, l, c):
    return {"time": t, "open": o, "high": h, "low": l, "close": c, "volume": 100}


BASE = [cd(i * 900, 100, 100.5, 99.5, 100) for i in range(25)]       # range 99.5..100.5, ATR ~1
T = 25 * 900


def atr_of(cs):
    return app.atr_value(cs, 14)


def test_clean_breakout_retest_confirms():
    brk = cd(T, 100, 101.3, 100, 101.0)
    ret = cd(T + 900, 101, 101.2, 100.55, 101.1)                      # touches within 0.10 ATR, closes above
    r = app.breakout_retest_confirm(BASE + [brk, ret], "LONG")
    assert r and r["event"] == "breakout_retest"


def test_loose_retest_no_longer_confirms():
    brk = cd(T, 100, 101.3, 100, 101.0)
    a = atr_of(BASE + [brk])
    ret = cd(T + 900, 101.4, 101.6, 100.5 + 0.2 * a, 101.5)          # low 0.2 ATR above level: old 0.25 ATR rule passed, new 0.10 fails
    assert app.breakout_retest_confirm(BASE + [brk, ret], "LONG") is None


def test_marginal_breakout_close_rejected():
    brk = cd(T, 100, 100.9, 100, 100.51)                              # closes 0.01 above the level: not a real break
    ret = cd(T + 900, 100.52, 100.7, 100.5, 100.6)
    assert app.breakout_retest_confirm(BASE + [brk, ret], "LONG") is None


def test_breakdown_mirror():
    brk = cd(T, 100, 100, 98.7, 99.0)
    ret = cd(T + 900, 99, 99.45, 98.8, 98.9)
    r = app.breakout_retest_confirm(BASE + [brk, ret], "SHORT")
    assert r and r["event"] == "breakdown_retest"
    loose = cd(T + 900, 98.6, 98.75, 98.4, 98.5)
    assert app.breakout_retest_confirm(BASE + [brk, loose], "SHORT") is None


def test_armed_breakout_expires():
    setup = {"event": "breakout_retest", "support": 100.5, "resistance": 101.5, "event_time": 1000, "atr": 1.0}
    fresh = 1000 + app.BREAKOUT_ARM_CANDLES * 900
    assert not app._breakout_arm_expired(setup, fresh)
    assert app._breakout_arm_expired(setup, fresh + 1)
    # spring/upthrust setups are never time-expired by this rule
    assert not app._breakout_arm_expired({"event": "spring", "event_time": 1}, 10 ** 9)


def test_invalidation_uses_expiry_and_level():
    setup = {"event": "breakout_retest", "support": 100.5, "resistance": 101.5, "event_time": 1000, "atr": 1.0}
    armed = {"setup": setup}
    ok_candle = [cd(1000 + 900, 101, 101.2, 100.9, 101.1)]
    assert not app._armed_setup_invalidated(armed, ok_candle, "LONG")
    old_candle = [cd(1000 + (app.BREAKOUT_ARM_CANDLES + 2) * 900, 101, 101.2, 100.9, 101.1)]
    assert app._armed_setup_invalidated(armed, old_candle, "LONG")
    broke_back = [cd(1900, 100.8, 100.9, 100.0, 100.2)]
    assert app._armed_setup_invalidated(armed, broke_back, "LONG")
