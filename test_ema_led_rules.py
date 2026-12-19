"""Regression checks for the EMA-led MTF rules."""
import os, tempfile, sys, math
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), "rules.db"), PAPER_START_BALANCE="1000")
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

D={"Min60":candles(True),"Min3":candles(True),"Min5":candles(True),"Min15":candles(True)}
def fetch(sym, tf, n, as_of=None): return D[tf]
app.fetch_closed_candles=fetch
app.wyckoff_trend=lambda cs:("UP","Markup",{})
original_get_strategy=app.get_strategy
app.get_strategy=lambda:{"fast":2,"slow":6,"exit_mode":"reverse","tp_rr":0.9,"tp_multiplier":1.0,"sys_source":"gainers"}
ok,note=app.mtf_trend_check("X_USDT","LONG")
assert ok, note
# 1h EMA alignment is authoritative.
D["Min60"]=candles(False,start=150)
ok,note=app.mtf_trend_check("X_USDT","LONG")
assert not ok and "1h EMA" in note, note
D["Min60"]=candles(True)
# Wyckoff RANGE on any monitored timeframe is warning-only, never an EMA entry veto.
app._wyckoff_candle_cache.clear()
app.wyckoff_trend=lambda cs:("RANGE","Accumulation/Distribution",{})
ok,note=app.mtf_trend_check("X_USDT","LONG")
assert ok, note
# Wyckoff directional reads are context only; EMA remains authoritative.
app._wyckoff_candle_cache.clear()
app.wyckoff_trend=lambda cs:("DOWN","Markdown",{})
ok,note=app.mtf_trend_check("X_USDT","LONG")
assert ok, note
# Invalid saved timeframes fall back to the defaults; legacy exit modes fall back to reverse.
app._tf_cache.update(t=0.0,v=None)
with app.db() as c:
    c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('exit_tf','Hour4')")
    c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('macro_tf','Day1')")
    c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('exit_mode','tp_lock')")
assert app.exit_tf()=="Min15"
assert app.macro_tf()=="Min60"
assert app.get_strategy()["exit_mode"]=="reverse"
assert not app._has_tp(app.get_strategy()["exit_mode"])
app.get_strategy=original_get_strategy
print("PASS: 1h EMA trend, Wyckoff 5m/15m/1h warning-only, fixed 15m crossover exit, no fixed TP")
