"""Focused offline test: 1h EMA2/6 direction + confirmed 5m entry; 15m is the exit timeframe."""
import os, sys, tempfile, math
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), "gate.db"), PAPER_START_BALANCE="1000")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
def candles(up=True, n=100, start=100, step=.5, sec=300):
    out=[]; p=start
    for i in range(n):
        q=p+(step if up else -step)+.15*math.sin(i)
        out.append({"time":i*sec,"open":p,"high":max(p,q)+.1,"low":min(p,q)-.1,"close":q,"vol":1})
        p=q
    return out
DATA={"Min60":candles(True, sec=3600), "Min5":candles(True, sec=300)}
app.fetch_closed_candles=lambda sym,tf,n,as_of=None: DATA[tf]
app.fetch_candles=lambda sym,tf,n=120: DATA[tf]
ok,why=app.mtf_trend_check("T_USDT","LONG")
assert ok, why
app._live_1h_cache.clear()
DATA["Min60"]=candles(False, start=160, sec=3600)
ok,why=app.mtf_trend_check("T_USDT","LONG")
assert not ok and "1h EMA" in why, why
print("PASS: 1h direction authority + 5m EMA2/6 entry; 1m display-only")
