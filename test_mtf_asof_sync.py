"""Regression tests: MTF validation must not read candles closed after the 1m trigger."""
import app


def _raw(times):
    return {
        "time": times,
        "open": [100.0] * len(times),
        "close": [101.0] * len(times),
        "high": [102.0] * len(times),
        "low": [99.0] * len(times),
        "vol": [10.0] * len(times),
        "amount": [1000.0] * len(times),
    }


def test_higher_timeframe_cutoff_uses_same_trigger_time(monkeypatch):
    # 15m candle starting at 0 closes at 900; the candle starting at 900 is future.
    monkeypatch.setattr(app, "fetch_klines", lambda symbol, interval=None, start=None, end=None, priority=False:
                        _raw([0, 900]) if interval == "Min15" else _raw([]))
    app._ema_cache.clear()
    got = app.fetch_closed_candles("TEST_USDT", "Min15", 10, as_of=908)
    assert [c["time"] for c in got] == [0]


def test_three_minute_aggregate_cutoff_uses_same_trigger_time(monkeypatch):
    # Trigger is the 1m candle ending at 180 + settle. Only 3m bucket [0,180) is closed.
    monkeypatch.setattr(app, "fetch_klines", lambda symbol, interval=None, start=None, end=None, priority=False:
                        _raw([0, 60, 120, 180, 240, 300]) if interval == "Min1" else _raw([]))
    app._ema_cache.clear()
    got = app.fetch_closed_candles("TEST_USDT", "Min3", 10, as_of=188)
    assert [c["time"] for c in got] == [0]
