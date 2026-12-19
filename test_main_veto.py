"""Current EMA 2/6 MTF macro filter and opposite-macro warning regression."""
import os, sys, tempfile, math
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), "mtf-macro.db"), PAPER_START_BALANCE="1000")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()

def candles(up, tf_seconds, n=100, start=100.0):
    out=[]; p=start
    for i in range(n):
        q=p+(0.5 if up else -0.5)+0.1*math.sin(i)
        out.append({"time":i*tf_seconds,"open":p,"high":max(p,q)+.1,"low":min(p,q)-.1,"close":q,"vol":1})
        p=q
    return out

DATA={tf:candles(True, sec) for tf,sec in (("Min60",3600),("Min5",300),("Min3",180))}
app.fetch_closed_candles=lambda symbol, tf, count, as_of=None: DATA[tf]
app.get_strategy=lambda:{"fast":2,"slow":6,"exit_mode":"tp","tp_rr":1.5,"tp_multiplier":1.0,"sys_source":"gainers"}

ok,note=app.mtf_trend_check("TEST_USDT","LONG")
assert ok, note
assert not app.one_hour_opposite_warning("TEST_USDT","LONG")

# Opposing macro EMA alignment blocks a new LONG and independently warns on an open LONG.
DATA["Min60"]=candles(False,3600,start=150)
ok,note=app.mtf_trend_check("TEST_USDT","LONG")
assert not ok and "1h EMA" in note, note
assert app.one_hour_opposite_warning("TEST_USDT","LONG")

# When all required EMA directions point down, SHORT is allowed.
DATA["Min60"]=candles(False,3600,start=150)
DATA["Min5"]=candles(False,300,start=150)
DATA["Min3"]=candles(False,180,start=150)
ok,note=app.mtf_trend_check("TEST_USDT","SHORT")
assert ok, note
print("PASS: configured macro EMA gates new entries; opposite macro alignment is warning-only for open positions")
