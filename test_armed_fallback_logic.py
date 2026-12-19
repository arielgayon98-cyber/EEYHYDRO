import os, tempfile, sys, time
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), "armed.db"), PAPER_START_BALANCE="1000")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()

def c(i, o, h, l, close, v=100):
    return {"time": i * 900, "open": o, "high": h, "low": l, "close": close, "volume": v}

# Spring on the 8th-candle lookback boundary is still accepted when its event candle has the required volume.
base = [c(i, 105, 110, 100, 105, 100) for i in range(24)]
recent = [c(24,105,109,98,101,150)] + [c(25+i,101,106,100,102,90) for i in range(7)]
ok, note = app.wyckoff_confirm(base + recent, "LONG")
assert ok and "Spring confirmed" in note, note

# A fallback HH/HL structure is accepted but explicitly tagged as fallback.
fb = [c(i, 105, 110, 100, 105) for i in range(24)] + [
    c(24,105,108,102,106), c(25,106,109,103,108), c(26,108,111,105,110)]
setup = app.fallback_15m_confirm(fb, "LONG")
assert setup and setup["event"].startswith("fallback_"), setup

# Per-symbol/per-side setup is persisted and retrievable until expiry.
levels = {"event":"breakout_retest", "support":100, "resistance":110, "extreme":98, "atr":2}
app._save_armed_setup("TEST_USDT", "LONG", levels, 123456)
armed = app._get_armed_setup("TEST_USDT", "LONG")
assert armed and armed["setup"] == levels and armed["setup_type"] == "breakout_retest", armed
# Setups no longer expire by time; they persist until a closed candle breaks the structure (support lost).
assert app._get_armed_setup("TEST_USDT", "LONG") is not None
broken = [c(0, 99, 100, 90, 95)]
assert app._armed_setup_invalidated(armed, broken, "LONG"), "close below support must invalidate"
assert not app._armed_setup_invalidated(armed, [c(0, 101, 105, 100, 103)], "LONG")
print("PASS: 8-candle Spring window, event-candle volume, fallback tagging, ARMED persistence and structural invalidation")
