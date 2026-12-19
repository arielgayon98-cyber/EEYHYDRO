import app


def candle(ts, o=1, h=2, l=0.5, c=1.5, v=10):
    return {"time": ts, "open": o, "high": h, "low": l, "close": c, "vol": v, "amount": v * c}


def test_three_minute_requires_all_three_source_minutes():
    good = app.aggregate_candles([candle(0), candle(60, c=1.7), candle(120, c=1.8)], 180)
    assert len(good) == 1
    assert good[0]["time"] == 0
    assert good[0]["open"] == 1
    assert good[0]["close"] == 1.8
    assert good[0]["vol"] == 30

    missing_middle = app.aggregate_candles([candle(0), candle(120)], 180)
    assert missing_middle == []

    duplicate_timestamp = app.aggregate_candles([candle(0), candle(0), candle(60), candle(120)], 180)
    assert len(duplicate_timestamp) == 1


def test_three_minute_buckets_do_not_mix_boundaries():
    rows = [candle(0), candle(60), candle(120), candle(180), candle(240)]
    out = app.aggregate_candles(rows, 180)
    assert [x["time"] for x in out] == [0]
