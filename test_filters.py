"""Regression checks for dashboard-configurable Volume, Chop and Trend filters."""
import os; os.environ["LOCK_STRATEGY_TF"]="0"
import os, tempfile
os.environ.update(EMA_FAST="5", EMA_SLOW="10", BTC_FILTER="false", SUPERTREND_FILTER="false")   # legacy EMA 5/10 checks; new defaults are tested in test_btc_filter.py
import app

fd, path = tempfile.mkstemp(suffix='.db'); os.close(fd)
app.DB_PATH = path
app.init_db()
try:
    code, _ = app.apply_settings({
        "trend_filter": True, "trend_ema": 100, "trend_timeframe": "Hour4",
        "chop_filter": True, "min_ema_gap_pct": 0.12, "adx_period": 20, "adx_min": 25,
        "volume_filter": True, "volume_mult": 2.5, "volume_lookback": 30,
    })
    assert code == 200
    f = app.get_filter_settings()
    assert f["trend_filter"] and f["trend_ema"] == 100 and f["trend_timeframe"] == "Hour4"
    assert f["chop_filter"] and f["min_ema_gap_pct"] == 0.12 and f["adx_period"] == 20 and f["adx_min"] == 25
    assert f["volume_filter"] and f["volume_mult"] == 2.5 and f["volume_lookback"] == 30
    print("PASS configurable filter values persist")

    code, _ = app.apply_settings({"trend_filter": False, "chop_filter": False, "volume_filter": False})
    assert code == 200
    f = app.get_filter_settings()
    assert not f["trend_filter"] and not f["chop_filter"] and not f["volume_filter"]
    print("PASS all filters can be switched OFF from Settings")
    code, _ = app.apply_settings({"tp_multiplier": 1.7})
    assert code == 200 and abs(app.get_strategy()["tp_multiplier"] - 1.7) < 1e-9
    print("PASS TP Multiplier persists in Settings")
    code, _ = app.apply_settings({"tp_multiplier": 0})
    assert code == 400
    print("PASS invalid TP Multiplier is rejected")


    for bad in ({"trend_timeframe": "Min3"}, {"trend_ema": 1}, {"adx_period": 1},
                {"volume_lookback": 201}, {"volume_mult": 0}, {"trend_filter": "true"}):
        code, _ = app.apply_settings(bad)
        assert code == 400, (bad, code)
    print("PASS invalid filter settings are rejected")

    # Higher-timeframe anti-wall checks: LONG rejects near resistance, SHORT near support.
    original_fetch = app.fetch_confirmed_htf
    original_room = app.sr_room
    original_sr_check = app.sr_check
    original_tf = dict(app.CURRENT_TF)
    try:
        app.CURRENT_TF.update(key="Min1", label="1m")
        app.apply_settings({"sr_filter": True, "sr_near_atr": 0.3,
                            "volume_filter": False, "chop_filter": False,
                            "trend_filter": False, "supertrend_filter": False})
        app.fetch_confirmed_htf = lambda sym, tf: [{"time": i * 300, "open": 100, "high": 101, "low": 99, "close": 100, "vol": 1} for i in range(20)]
        app.sr_check = lambda *args: ("ok", "S&R ok")
        app.sr_room = lambda candles, price, source: {
            "atr": 1.0,
            "resistance": {"price": 100.2, "atr": 0.2, "pct": 0.2, "name": "R"},
            "support": {"price": 99.8, "atr": 0.2, "pct": 0.2, "name": "S"},
            "levels": []}
        passed, note = app.evaluate_filters("BTC_USDT", "LONG", [{"vol": 1}], 101, 100, 100)
        assert not passed and "resistance" in note.lower(), note
        print("PASS BUY rejected near higher-timeframe resistance")
        passed, note = app.evaluate_filters("BTC_USDT", "SHORT", [{"vol": 1}], 99, 100, 100)
        assert not passed and "support" in note.lower(), note
        print("PASS SHORT rejected near higher-timeframe support")
        app.sr_room = lambda candles, price, source: {
            "atr": 1.0,
            "resistance": {"price": 102.0, "atr": 2.0, "pct": 2.0, "name": "R"},
            "support": {"price": 98.0, "atr": 2.0, "pct": 2.0, "name": "S"},
            "levels": []}
        passed, note = app.evaluate_filters("BTC_USDT", "LONG", [{"vol": 1}], 101, 100, 100)
        assert passed, note
        print("PASS entries allowed when clear of higher-timeframe walls")
    finally:
        app.fetch_confirmed_htf = original_fetch
        app.sr_room = original_room
        app.sr_check = original_sr_check
        app.CURRENT_TF.clear()
        app.CURRENT_TF.update(original_tf)

    # 5m ATR-based TP multiplier scales the target linearly.
    original_fetch = app.fetch_confirmed_htf
    try:
        candles = [{"time": i * 300, "open": 100, "high": 101, "low": 99, "close": 100, "vol": 1} for i in range(30)]
        app.fetch_confirmed_htf = lambda sym, tf: candles
        one = app.five_minute_tp_target("BTC_USDT", "LONG", 100, {"tp_multiplier": 1.0})
        two = app.five_minute_tp_target("BTC_USDT", "LONG", 100, {"tp_multiplier": 2.0})
        assert round(two - 100, 8) == round((one - 100) * 2, 8), (one, two)
        print("PASS 5m ATR TP scales with TP Multiplier")
    finally:
        app.fetch_confirmed_htf = original_fetch

    # The chart Supertrend overlay only emits closed-candle line points.
    st_points = app.supertrend_series(candles, 10, 3.0)
    assert st_points and all("value" in point and point["direction"] in ("UP", "DOWN") for point in st_points)
    print("PASS Supertrend chart series calculation")

finally:
    try: os.remove(path)
    except OSError: pass
