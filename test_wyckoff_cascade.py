"""Wyckoff 5m/15m/1h must warn, never veto the EMA-led entry."""
import os, sys, tempfile, math
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), "wyckoff-warning.db"), PAPER_START_BALANCE="1000")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()

def candles(up=True, n=100, start=100):
    out=[]; p=start
    for i in range(n):
        q=p+(0.5 if up else -0.5)+0.15*math.sin(i)
        out.append({"time":i*3600,"open":p,"high":max(p,q)+.1,"low":min(p,q)-.1,"close":q,"vol":1})
        p=q
    return out

DATA={"Min60":candles(True), "Min3":candles(True), "Min5":candles(True), "Min15":candles(True)}
app.fetch_closed_candles=lambda sym, tf, n, as_of=None: DATA[tf]
app.get_strategy=lambda:{"fast":2,"slow":6,"exit_mode":"reverse","tp_rr":1.0,"tp_multiplier":1.0}
app.wyckoff_trend=lambda cs:("RANGE", "Accumulation/Distribution", {})
ok, note=app.mtf_trend_check("TEST_USDT", "LONG")
assert ok, note
assert "5m Wyckoff RANGE" in note and "15m Wyckoff RANGE" in note and "1h Wyckoff RANGE" in note, note
# Wyckoff direction disagreement is advisory; EMA direction remains authoritative.
app.wyckoff_trend=lambda cs:("DOWN", "Markdown", {})
ok, note=app.mtf_trend_check("TEST_USDT", "LONG")
assert ok, note
# 1h EMA direction still gates the entry, independent of Wyckoff.
DATA["Min60"]=candles(False, start=150)
ok, note=app.mtf_trend_check("TEST_USDT", "LONG")
assert not ok and "1h EMA" in note, note
print("PASS: Wyckoff RANGE/phase on 5m, 15m, 1h is warning-only; 1h EMA remains the trend gate")
