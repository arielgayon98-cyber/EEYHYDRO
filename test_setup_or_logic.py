import os, tempfile, sys
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), "test.db"), PAPER_START_BALANCE="1000")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app

def c(i, o, h, l, close, v=100):
    return {"time": i*900, "open": o, "high": h, "low": l, "close": close, "volume": v}

# Stable 24-candle range, then close above range, then retest and hold.
base = [c(i, 105, 110, 100, 105) for i in range(24)]
long = base + [c(24, 109, 113, 108, 112), c(25, 112, 113, 109.8, 111), c(26, 111, 113, 110.5, 112)]
assert app.breakout_retest_confirm(long, "LONG"), "bullish breakout/retest should confirm"
ok, note, levels = app.mtf_15m_setup_confirm(long, "LONG")
assert ok and "breakout_retest confirmed" in note and levels["event"] == "breakout_retest", (ok, note, levels)
assert levels["resistance"] > long[-1]["close"], "projected target should be beyond entry price"

short = [c(i, 105, 110, 100, 105) for i in range(24)] + [c(24, 101, 102, 97, 98), c(25, 98, 100.2, 97, 99), c(26, 99, 99.5, 96, 97)]
assert app.breakout_retest_confirm(short, "SHORT"), "bearish breakdown/retest should confirm"
ok, note, levels = app.mtf_15m_setup_confirm(short, "SHORT")
assert ok and "breakdown_retest confirmed" in note and levels["event"] == "breakdown_retest", (ok, note, levels)
assert levels["support"] < short[-1]["close"], "projected target should be below entry price"

# A breakout without a later retest must not qualify.
no_retest = base + [c(24, 111, 114, 111, 113), c(25, 113, 115, 112.8, 114), c(26, 114, 116, 113.5, 115)]
assert app.breakout_retest_confirm(no_retest, "LONG") is None
print("PASS: 15m Wyckoff OR confirmed breakout/retest (LONG/SHORT), closed candles only")
