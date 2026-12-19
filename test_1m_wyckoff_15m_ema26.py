"""Focused offline test for 1m Wyckoff + 15m EMA2/EMA6 + 1h authority."""
import os,sys,tempfile,math
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(),"gate.db"),PAPER_START_BALANCE="1000")
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
def pack(vals): return [{"time":i*60,"open":x,"high":x+.1,"low":x-.1,"close":x,"vol":1} for i,x in enumerate(vals)]
def trend(up=True,start=100): return pack([start+(i if up else -i)*.5+2*math.sin(i/3) for i in range(100)])
def spring():
 c=[]
 for i in range(33):
  lo,hi=(100,101.2) if i%2==0 else (100.8,102)
  c.append({"time":i*60,"open":lo+.2,"high":hi,"low":lo,"close":hi-.2,"vol":1})
 c.append({"time":1980,"open":100.6,"high":100.9,"low":99.2,"close":100.7,"vol":1})
 return c
# Bullish EMA cross happens near the end, with EMA2 above EMA6.
def ema_up(): return pack([120-i*.15 for i in range(50)]+[112+j*3 for j in range(4)])
DATA={"Min60":trend(True),"Min15":ema_up(),"Min1":spring()}
app.fetch_closed_candles=lambda sym,tf,n: DATA[tf]
ok,why=app.mtf_trend_check("T_USDT","LONG")
assert ok,why
DATA["Min60"]=trend(False,160)
ok,why=app.mtf_trend_check("T_USDT","LONG")
assert not ok and "1h authority" in why,why
DATA["Min60"]=trend(True)
DATA["Min15"]=pack([100+i*.1 for i in range(45)])
ok,why=app.mtf_trend_check("T_USDT","LONG")
assert not ok and "15m confirmation" in why,why
print("PASS: 1m Wyckoff + 15m EMA2/EMA6 cross + 1h direction authority")
