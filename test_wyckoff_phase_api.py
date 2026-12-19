"""Offline: /api/wyckoff-phase returns the 1h phase + veto flags. Run: python test_wyckoff_phase_api.py"""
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
def wave(n, drift):
    out = []
    for i in range(n):
        p = 100 + drift * i + 3 * math.sin(i / 3.0)
        out.append({"time": 1000 + i * 3600, "open": p, "high": p + 0.6, "low": p - 0.6, "close": p + 0.1, "vol": 1})
    return out
DATA = {}
app.fetch_closed_candles = lambda s, tf, n: DATA[s]
DATA["UP_USDT"], DATA["DN_USDT"], DATA["FL_USDT"], DATA["SH_USDT"] = wave(120, .5), wave(120, -.5), wave(120, 0), wave(10, 0)
r = app.api_wyckoff_phase("UP_USDT")
check("uptrend -> Markup, SHORT blocked", r.get("trend") == "UP" and r["phase"] == "Markup" and r["short_blocked"] and not r["long_blocked"], r)
r = app.api_wyckoff_phase("DN_USDT")
check("downtrend -> Markdown, LONG blocked", r.get("trend") == "DOWN" and r["phase"] == "Markdown" and r["long_blocked"] and not r["short_blocked"], r)
r = app.api_wyckoff_phase("FL_USDT")
check("flat/range -> both sides blocked until direction confirmed", r.get("trend") == "RANGE" and r["long_blocked"] and r["short_blocked"], r)
r = app.api_wyckoff_phase("SH_USDT")
check("too few candles -> waiting, no crash", r.get("trend") is None, r)
app.MAIN_TREND_VETO = False; app._wy_cache.clear()
r = app.api_wyckoff_phase("DN_USDT")
check("veto OFF -> nothing blocked", not r["long_blocked"], r)
print("\nFAILED: %s" % fails if fails else "\nALL PASSED"); sys.exit(1 if fails else 0)
