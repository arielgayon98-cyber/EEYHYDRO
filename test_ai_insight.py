"""Offline: /api/ai-insight (rule-based EEY AI). Run: python test_ai_insight.py"""
import os, sys, tempfile, math
os.environ["LOCK_STRATEGY_TF"] = "1"
TMP = tempfile.mkdtemp()
os.environ.update(DB_PATH=os.path.join(TMP, "t.db"), PAPER_START_BALANCE="1000", LEVERAGE="20")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
fails = []
def check(n, ok, info=""):
    print(("PASS  " if ok else "FAIL  ") + n + ("" if ok else f"   -> {info}"))
    if not ok: fails.append(n)
def wave(n, drift, jump=0):
    out = []
    for i in range(n):
        p = 100 + drift * i + 3 * math.sin(i / 3.0) + (jump if i >= n - 3 else 0)
        out.append({"time": 1000 + i * 3600, "open": p, "high": p + 0.6, "low": p - 0.6, "close": p + 0.1, "vol": 1})
    return out
DATA = {}
app.fetch_closed_candles = lambda s, tf, n: DATA[s]
app._ticker_price = lambda s: DATA[s][-1]["close"]
DATA["UP_USDT"], DATA["DN_USDT"], DATA["FL_USDT"], DATA["SH_USDT"], DATA["BO_USDT"] = wave(120, .5), wave(120, -.5), wave(120, 0), wave(10, 0), wave(120, 0, jump=12)
r = app.api_ai_insight("UP_USDT")
check("uptrend -> BULLISH, SHORT blocked, notes in Filipino", r["bias"] in ("BULLISH", "LEAN BULLISH") and r["short_blocked"] and any("Markup" in n for n in r["notes"]), r.get("bias"))
r = app.api_ai_insight("DN_USDT")
check("downtrend -> BEARISH, LONG blocked", r["bias"] in ("BEARISH", "LEAN BEARISH") and r["long_blocked"] and any("BAWAL ang LONG" in n for n in r["notes"]), r.get("bias"))
r = app.api_ai_insight("FL_USDT")
check("flat/range -> both sides blocked by strict main trend lock, has zone + range", r["long_blocked"] and r["short_blocked"] and r["range"] and 0 <= r["range"]["pos"] <= 100, r)
r = app.api_ai_insight("BO_USDT")
check("jump above base -> breakout UP reported", r["range"]["breakout"] and r["range"]["breakout"]["dir"] == "UP", r["range"])
r = app.api_ai_insight("SH_USDT")
check("too few candles -> no crash, no range", r["range"] is None and r["tfs"][0]["trend"] is None, r)
check("response has disclaimer + confidence 0-100", "financial advice" in r["disclaimer"] and 0 <= r["confidence"] <= 100)
print("\nFAILED: %s" % fails if fails else "\nALL PASSED"); sys.exit(1 if fails else 0)
