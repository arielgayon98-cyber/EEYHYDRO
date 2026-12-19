"""Wyckoff mode routing, Sniper only in a 1h Range, MIN_RR only with a TP. Offline."""
import os, sys, tempfile
os.environ["DB_PATH"] = tempfile.mkdtemp() + "/t.db"
import app; app.init_db() if hasattr(app,"init_db") else None
bad = []
def check(name, ok, got=""):
    print("PASS " if ok else "FAIL ", name, "" if ok else got)
    if not ok: bad.append(name)
T, cur, S = {}, {}, {"ok": True}
def fetch(s, tf, n):
    cur["tf"] = tf
    if T.get(tf) == "ERR": raise RuntimeError("down")
    return []
real = app.wyckoff_trend
app.fetch_closed_candles = fetch
app.wyckoff_trend = lambda c: (T[cur["tf"]], T[cur["tf"]], {})
app.mtf_reversal_check = lambda s, g: (S["ok"], "spring" if S["ok"] else "no event")
def run(mode, h1, snipe=True, rest="UP", sig="LONG"):
    T.update(Min60=h1, Min15=rest, Min5=rest); S["ok"] = snipe
    app.get_wyckoff_mode = lambda: mode
    return app.entry_path("X", sig)
for mode, h1, snipe, rest, sig, want in [
  ("trend","UP",False,"UP","LONG","trend"), ("trend","RANGE",True,"UP","LONG",None),
  ("both","UP",False,"UP","LONG","trend"), ("both","RANGE",True,"UP","LONG","reversal"),
  ("both","RANGE",True,"UP","SHORT","reversal"), ("both","RANGE",False,"UP","LONG",None),
  ("both","UP",True,"UP","SHORT",None), ("both","DOWN",True,"UP","LONG",None),
  ("both","UP",True,"RANGE","LONG",None), ("both","ERR",True,"UP","LONG",None),
  ("both",None,True,"UP","LONG",None), ("reversal","RANGE",True,"UP","LONG","reversal"),
  ("reversal","UP",True,"UP","LONG",None), ("reversal","DOWN",True,"UP","SHORT",None)]:
    p, note = run(mode, h1, snipe, rest, sig)
    check(f"{mode:8} 1h={h1} rest={rest} sniper={snipe} {sig} -> {want}", p == want, (p, note))
check("no duplicated 1h label", "1h 1h" not in run("trend", "RANGE")[1])
app.get_wyckoff_mode = lambda: "trend"
app.get_trade_style = lambda: "intraday"; app.get_leverage = lambda: 10
app.wyckoff_trend = lambda c: ("UP", "Markup", dict(swing_high=103, swing_low=99, atr=.5))
for ex in app.EXIT_MODES:
    app.CURRENT_STRAT["exit_mode"] = ex
    sl, tp, note = app.structure_trade_levels("X", "LONG", 100.5)
    check(f"low R:R, exit={ex}", (sl is not None) == (ex == "reverse"), note)
app.CURRENT_STRAT["exit_mode"] = "reverse"
app.wyckoff_trend = lambda c: ("UP", "Markup", dict(swing_high=115, swing_low=90, atr=.5))
check("reverse still skips when the SL is too far", app.structure_trade_levels("X", "LONG", 100)[0] is None)
print("FAILED:" if bad else "ALL PASSED", bad or ""); sys.exit(bool(bad))
