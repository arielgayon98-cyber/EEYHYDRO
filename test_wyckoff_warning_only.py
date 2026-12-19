"""Wyckoff phase/event warnings are advisory; EMA MTF alone controls entry permission."""
import os, sys, tempfile, math
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), "wyckoff-warning.db"), PAPER_START_BALANCE="1000")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()

def candles(up=True, n=100, start=100, seconds=60):
    out=[]; p=start
    for i in range(n):
        q=p+(0.5 if up else -0.5)+0.15*math.sin(i)
        out.append({"time":i*seconds,"open":p,"high":max(p,q)+.1,"low":min(p,q)-.1,"close":q,"vol":1})
        p=q
    return out

DATA={"Min60":candles(True, seconds=3600), "Min3":candles(True, seconds=180),
      "Min5":candles(True, seconds=300), "Min15":candles(True, seconds=900)}
app.fetch_closed_candles=lambda sym, tf, n, as_of=None: DATA[tf]
app.get_strategy=lambda:{"fast":2,"slow":6,"exit_mode":"reverse","tp_rr":1.0,"tp_multiplier":1.0,"sys_source":"gainers"}

# A RANGE/CHOP Wyckoff read on every monitored timeframe must not veto a valid EMA cascade.
app.wyckoff_trend=lambda cs:("RANGE", "Accumulation/Distribution", {"atr":1.0,"swing_high":200.0,"swing_low":1.0})
app._wyckoff_candle_cache.clear()
warns=app.wyckoff_mtf_warnings("TEST_USDT", as_of=999999)
assert any("5m Wyckoff RANGE/CHOP" in x for x in warns), warns
assert any("15m Wyckoff RANGE/CHOP" in x for x in warns), warns
assert any("1h Wyckoff RANGE/CHOP" in x for x in warns), warns
ok, note=app.mtf_trend_check("TEST_USDT", "LONG")
assert ok, note

# A bearish Wyckoff phase also remains advisory while EMA direction stays bullish.
app._wyckoff_candle_cache.clear()
app.wyckoff_trend=lambda cs:("DOWN", "Markdown", {"atr":1.0,"swing_high":200.0,"swing_low":1.0})
app.wyckoff_mtf_warnings("TEST_USDT", as_of=1000000)  # bearish phase is advisory even if it emits no proximity warning
ok, note=app.mtf_trend_check("TEST_USDT", "LONG")
assert ok, note

# EMA disagreement still blocks the entry; Wyckoff cannot override the EMA gate.
DATA["Min60"]=candles(False, start=150, seconds=3600)
ok, note=app.mtf_trend_check("TEST_USDT", "LONG")
assert not ok and "1h EMA" in note, note

payload=app.strategy_payload()
assert payload["mtf"]["wyckoff_warning_only"] is True
assert payload["mtf"]["wyckoff_entry"] is False
assert "warning-only" in payload["mtf"]["setup_logic"]
print("PASS: Wyckoff phase/events are advisory only; EMA MTF controls entry permission")
