"""Offline test of the EMA-led profit lock (pure function). Stubs fastapi so it runs without web deps."""
import os, sys, types, tempfile
from unittest.mock import MagicMock
for m in ("fastapi", "fastapi.middleware", "fastapi.middleware.gzip", "fastapi.responses"):
    try: __import__(m)
    except Exception: sys.modules[m] = MagicMock()
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), "t.db"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app  # noqa: E402

FAILS = []
def check(name, cond, extra=""):
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f"   -> {extra}"))
    if not cond: FAILS.append(name)

def mk(closes, t0=0, sec=300):
    return [{"time": t0 + i * sec, "close": c, "open": c, "high": c, "low": c, "vol": 1.0} for i, c in enumerate(closes)]

uptrend = [100 + i * 0.2 for i in range(40)]                 # steady rise: close stays above EMA6
f = lambda **k: app.ema_profit_lock_check(**{**dict(side="LONG", entry=100.0, sl_level=99.0, peak_price=101.5,
        price=107.0, candles=mk(uptrend), slow_period=6, tf_sec=300, opened_ts=0, activate_r=1.0), **k})

check("LONG not armed below +1R -> no close", not f(peak_price=100.8, candles=None)[0])
check("LONG armed, close above EMA6 -> hold (1m/3m pullback ignored)", not f(price=105.0)[0])
drop = uptrend + [uptrend[-1] - 3.0]                          # last closed 5m candle breaks under EMA6
check("LONG armed, 5m closes under EMA6 and price still under -> close", f(candles=mk(drop), price=104.0)[0])
check("LONG spike armed, old closed candle under EMA6 but live price back above -> hold", not f(candles=mk(drop), price=110.0)[0])
check("LONG armed but wrong-side candle closed before the trade opened -> hold", not f(candles=mk(drop), price=104.0, opened_ts=10**9)[0])
check("LONG below 1R even if candle breaks EMA -> hold (normal SL handles it)", not f(peak_price=100.5, candles=mk(drop), price=104.0)[0])

down = [140 - i * 0.2 for i in range(40)]
g = lambda **k: app.ema_profit_lock_check(**{**dict(side="SHORT", entry=140.0, sl_level=141.0, peak_price=138.0,
        price=130.0, candles=mk(down), slow_period=6, tf_sec=300, opened_ts=0, activate_r=1.0), **k})
check("SHORT armed, close below EMA6 -> hold", not g()[0])
pop = down + [down[-1] + 3.0]
check("SHORT armed, 5m closes above EMA6 and price above -> close", g(candles=mk(pop), price=135.0)[0])
check("no stop level -> lock disabled, never closes", not f(sl_level=None)[0])

ts = app.get_trail_settings() if hasattr(app, "init_db") and (app.init_db() or True) else {}
check("default lock mode is ema, activation 1R", ts.get("profit_lock_mode") == "ema" and ts.get("profit_lock_activate_r") == 1.0, ts)
print("\nALL PASS" if not FAILS else f"\n{len(FAILS)} FAILED: {FAILS}")
sys.exit(1 if FAILS else 0)
