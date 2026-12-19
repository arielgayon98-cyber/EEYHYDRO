
import os, tempfile, sys, math, time
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(),"smoke.db"), PAPER_START_BALANCE="1000")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
def candles(up=True, n=100, start=100):
    out=[]; p=start
    for i in range(n):
        q=p+(0.5 if up else -0.5)+0.15*math.sin(i)
        out.append({"time":i*60,"open":p,"high":max(p,q)+.1,"low":min(p,q)-.1,"close":q,"vol":1})
        p=q
    return out
D={"Min60":candles(True),"Min5":candles(True),"Min15":candles(True),"Min3":candles(True),"Min1":candles(True)}
app.fetch_closed_candles=lambda sym,tf,n,as_of=None:D[tf]
ok,why=app.mtf_trend_check("X_USDT","LONG")
assert ok,why
D["Min3"]=candles(False,start=150)
ok,why=app.mtf_trend_check("X_USDT","LONG")
assert not ok and "3m EMA2/6 is not aligned" in why,why
D["Min3"]=candles(True)
D["Min60"]=candles(False,start=150)
ok,why=app.mtf_trend_check("X_USDT","LONG")
assert not ok and "1h EMA" in why,why
D["Min60"]=candles(True)
D["Min5"]=candles(False,start=150)
ok,why=app.mtf_trend_check("X_USDT","LONG")
assert not ok and "5m EMA" in why,why
D["Min5"]=candles(True)
# Exit helper detects only the confirmed latest 15m cross.
D["Min15"]=[{"time":i*900,"open":v,"high":v+.1,"low":v-.1,"close":v,"vol":1} for i,v in enumerate([100+i*.3 for i in range(40)]+[112-j*1.0 for j in range(3)])]
assert app.fifteen_minute_exit_confirmed("X_USDT","LONG")
assert not app.fifteen_minute_exit_confirmed("X_USDT","SHORT")
# A cross before the position opened must not close that later position.
assert not app.fifteen_minute_exit_confirmed("X_USDT","LONG", opened_at=D["Min15"][-1]["time"] + 900)
# A cross after the open time must still be found even if it is no longer the latest candle.
assert app.fifteen_minute_exit_confirmed("X_USDT","LONG", opened_at=D["Min15"][35]["time"])
# 1h opposite alignment is a warning only; it must not be treated as an exit signal.
D["Min60"]=[{"time":i*3600,"open":v,"high":v+.1,"low":v-.1,"close":v,"vol":1} for i,v in enumerate([150-i*.3 for i in range(40)])]
assert app.one_hour_opposite_warning("X_USDT","LONG")
assert not app.one_hour_opposite_warning("X_USDT","SHORT")
print("PASS cascade, 15m exit, and 4h macro-warning smoke tests")
