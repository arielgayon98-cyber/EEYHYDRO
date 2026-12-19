"""Offline tests for ATR-based SL / working R:R ratio / same-side cap. Run: python test_risk_atr.py"""
import os, sys, tempfile
os.environ["LOCK_STRATEGY_TF"] = "0"
TMP = tempfile.mkdtemp()
os.environ.update(DB_PATH=os.path.join(TMP, "t.db"), PAPER_START_BALANCE="1000", LEVERAGE="20", MARGIN_PER_TRADE="50",
                  MAX_OPEN_POSITIONS="5", MAX_SAME_SIDE="3", SL_MODE="atr", SL_ATR_MULT="1.2", SL_MIN_PCT="0.5", STOP_LOSS_PCT="2")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
fails = []
def check(name, ok, info=""):
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f"   -> {info}"))
    if not ok: fails.append(name)

def fake_atr(a):
    app.fetch_confirmed_htf = lambda s, i: [1] * 30
    app.atr_value = lambda c, p=14: a
st = {"exit_mode": "both", "tp_rr": 0.9, "tp_multiplier": 1.0}
# ATR 0.8 on price 100 -> SL dist 0.96 (0.96%), TP 0.864
fake_atr(0.8)
sl, tp = app.five_minute_levels("X_USDT", "LONG", 100, st)
check("LONG: SL = 1.2 x ATR below entry", abs(sl - 99.04) < 1e-9, sl)
check("LONG: TP = SL distance x 0.9 above entry", abs(tp - 100.864) < 1e-9, tp)
sl, tp = app.five_minute_levels("X_USDT", "SHORT", 100, {**st, "tp_rr": 1.8})
check("SHORT: SL above, TP = SL dist x 1.8 below (ratio toggle works)", abs(sl - 100.96) < 1e-9 and abs(tp - (100 - 0.96 * 1.8)) < 1e-9, (sl, tp))
sl, tp = app.five_minute_levels("X_USDT", "LONG", 100, {**st, "tp_multiplier": 2.0})
check("TP multiplier scales TP", abs(tp - (100 + 0.96 * 0.9 * 2)) < 1e-9, tp)
fake_atr(5.0)   # huge ATR -> capped at STOP_LOSS_PCT 2%
sl, _ = app.five_minute_levels("X_USDT", "LONG", 100, st)
check("SL capped at STOP_LOSS_PCT", abs(sl - 98.0) < 1e-9, sl)
fake_atr(0.01)  # tiny ATR -> floored at SL_MIN_PCT 0.5%
sl, _ = app.five_minute_levels("X_USDT", "LONG", 100, st)
check("SL floored at SL_MIN_PCT", abs(sl - 99.5) < 1e-9, sl)
fake_atr(None)
check("no ATR -> None (entry waits)", app.five_minute_levels("X_USDT", "LONG", 100, st) is None)
fake_atr(0.8)
sl, tp = app.five_minute_levels("X_USDT", "LONG", 100, {**st, "exit_mode": "reverse"})
check("reverse mode: SL set, no TP", sl is not None and tp is None)

# --- stored SL is used by check_risk
app.CURRENT_STRAT.update(exit_mode="both", tp_rr=0.9, tp_multiplier=1.0)
with app.db() as c:
    app._open(c, "A_USDT", "LONG", 100.0, "t", tp_target=101.0, sl_target=99.0)
app.check_risk({"A_USDT": 99.2})
check("price above stored SL: still open", any(p["symbol"] == "A_USDT" for p in app.get_positions()))
app.check_risk({"A_USDT": 98.9})
check("price through stored SL (99, not fixed 2%): closed", not any(p["symbol"] == "A_USDT" for p in app.get_positions()))
last = app.get_account()
with app.db() as c:
    r = c.execute("SELECT reason FROM trades WHERE symbol='A_USDT' AND action='CLOSE'").fetchone()
check("close reason says STOP LOSS", r and "STOP LOSS" in r["reason"], r and r["reason"])

# --- legacy position without sl_level still uses fixed STOP_LOSS_PCT
with app.db() as c:
    app._open(c, "B_USDT", "SHORT", 100.0, "t")
app.check_risk({"B_USDT": 101.5})
check("no sl_level: fixed 2% SL still applies (not hit at 1.5%)", any(p["symbol"] == "B_USDT" for p in app.get_positions()))
app.check_risk({"B_USDT": 102.1})
check("no sl_level: fixed 2% SL hit at 2.1%", not any(p["symbol"] == "B_USDT" for p in app.get_positions()))

# --- same-side cap
for i in range(4):
    with app.db() as c:
        ok = app._open(c, f"S{i}_USDT", "SHORT", 10.0, "t")
    check(f"short #{i+1} {'opens' if i < 3 else 'blocked by same-side cap (3)'}", ok == (i < 3), ok)
with app.db() as c:
    ok = app._open(c, "L0_USDT", "LONG", 10.0, "t")
check("opposite side still allowed", ok)
with app.db() as c:
    ok = app._open(c, "M0_USDT", "SHORT", 10.0, "t", enforce_cap=False)
check("manual order ignores same-side cap", ok)
print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
