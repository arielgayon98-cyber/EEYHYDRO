"""Offline test for the 1h / 5m / 15m cascade displayed on the 1m master monitor."""
import os, sys, tempfile, math
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), "t.db"), PAPER_START_BALANCE="1000", LEVERAGE="20")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
fails=[]
def check(name, ok, info=""):
    print(("PASS  " if ok else "FAIL  ")+name+("" if ok else f" -> {info}"))
    if not ok: fails.append(name)
def wave(n, drift, sec):
    out=[]
    for i in range(n):
        p=100+drift*i+3*math.sin(i/3)
        out.append({"time":1000+i*sec,"open":p,"high":p+.6,"low":p-.6,"close":p+.1,"vol":1})
    return out
DATA={}
for sym,drift in (("UP_USDT",.5),("DN_USDT",-.5),("FL_USDT",0)):
    DATA[sym]={"Min60":wave(120,drift,3600),"Min5":wave(120,drift,300),"Min15":wave(120,drift,900),"Min30":wave(120,drift,1800),"Min1":wave(120,drift,60)}
app.fetch_closed_candles=lambda sym,tf,n,as_of=None: DATA[sym][tf]
app.fetch_candles=lambda sym,tf,n=120: DATA[sym][tf]
app._ticker_price=lambda sym: DATA[sym]["Min1"][-1]["close"]
r=app.api_ai_insight("UP_USDT")
check("uptrend reads 1h context, 5m entry, 15m/30m exits and 1m monitor", r["bias"]=="BULLISH" and r["tfs"][0]["ema"]=="UP" and r["tfs"][1]["ema"]=="UP" and r["tfs"][4]["tf"]=="1m", r)
r=app.api_ai_insight("DN_USDT")
check("downtrend reads bearish direction", r["bias"]=="BEARISH" and r["tfs"][0]["ema"]=="DOWN", r)
r=app.api_ai_insight("FL_USDT")
check("flat market waits for fresh 5m crossover", r["allowed_side"]=="WAIT" and r["long_blocked"] and r["short_blocked"], r)
check("response describes pure 5m entry, 15m/30m exit and 1m monitor", all(x in r["direction_mode"] for x in ("1h","5m","15m","1m")), r)
check("Wall Cross and Sideways Cross are warning-only monitor outputs", any("Wall Cross" in n for n in r["notes"]) and any("Sideways Cross" in n for n in r["notes"]) and r["warnings"]["warning_only"], r)
check("response has disclaimer and confidence 0-100", "display/monitoring only" in r["disclaimer"] and 0<=r["confidence"]<=100)
print("\nFAILED: %s"%fails if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
