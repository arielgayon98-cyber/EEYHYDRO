import os, tempfile, sys, math
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), "smoke.db"), PAPER_START_BALANCE="1000")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
def candles(up=True, n=100, start=100, sec=300):
    out=[]; p=start
    for i in range(n):
        q=p+(0.5 if up else -0.5)+0.15*math.sin(i)
        out.append({"time":i*sec,"open":p,"high":max(p,q)+.1,"low":min(p,q)-.1,"close":q,"vol":1})
        p=q
    return out
D={"Min60":candles(True,sec=3600),"Min5":candles(True),"Min15":candles(True,sec=900)}
app.fetch_closed_candles=lambda sym,tf,n,as_of=None:D[tf]
app.fetch_candles=lambda sym,tf,n=120:D[tf]
ok,why=app.mtf_trend_check("X_USDT","LONG")
assert ok,why
app._live_1h_cache.clear()
app._live_1h_cache.clear()
D["Min60"]=candles(False,start=150,sec=3600)
ok,why=app.mtf_trend_check("X_USDT","LONG")
assert ok and "no 1m/3m/1h entry filter" in why,why
D["Min15"]=[{"time":i*900,"open":v,"high":v+.1,"low":v-.1,"close":v,"vol":1} for i,v in enumerate([100+i*.3 for i in range(40)]+[112-j*1.0 for j in range(3)])]
assert app.fifteen_minute_exit_confirmed("X_USDT","LONG")
assert not app.fifteen_minute_exit_confirmed("X_USDT","SHORT")
assert not app.fifteen_minute_exit_confirmed("X_USDT","LONG", opened_at=D["Min15"][-1]["time"] + 900)
assert app.fifteen_minute_exit_confirmed("X_USDT","LONG", opened_at=D["Min15"][35]["time"])
print("PASS: pure 5m EMA cross entry; 15m confirmed opposite-cross exit")
