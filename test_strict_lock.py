"""Offline test of the STRICT TP LOCK exit mode (exit_mode = tp_lock). No internet, no MEXC."""
import os; os.environ["LOCK_STRATEGY_TF"] = "0"
import sys, tempfile
TMP = tempfile.mkdtemp()
os.environ.update(DB_PATH=os.path.join(TMP, "lock.db"), PAPER_START_BALANCE="1000", LEVERAGE="20", MARGIN_PER_TRADE="50", STOP_LOSS_PCT="2", SL_MODE="pct")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app  # noqa: E402

FAILS = []
def check(name, cond, extra=""):
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f"   -> {extra}"))
    if not cond: FAILS.append(name)

app.init_db()
app.apply_settings({"timeframe": "Min3", "exit_mode": "tp_lock", "supertrend_filter": False, "trend_filter": False,
                    "chop_filter": False, "volume_filter": False, "sr_filter": False, "btc_filter": False})
app.CURRENT_STRAT.update(app.get_strategy())
app.evaluate_filters = lambda *args, **kwargs: (True, "test MTF filters passed")
app.CURRENT_TF.update(key="Min3", label="3m")
app.five_minute_levels = lambda sym, side, entry, st=None: (entry * 0.98 if side == "LONG" else entry * 1.02, entry * 1.01 if side == "LONG" else entry * 0.99)
S = "BTC_USDT"
n = [0]
def cross(signal, price=100.0):
    n[0] += 1
    app.handle_signal(S, signal, [{"time": 1000 + n[0] * 180, "close": price, "vol": 1.0}], 1.0, 1.0)
def pos(): 
    with app.db() as c:
        r = c.execute("SELECT side FROM positions WHERE symbol=?", (S,)).fetchone()
    return r["side"] if r else None
def last_status():
    with app.db() as c:
        return c.execute("SELECT signal,status,note FROM signals ORDER BY id DESC LIMIT 1").fetchone()

check("mode accepted", app.CURRENT_STRAT["exit_mode"] == "tp_lock", app.CURRENT_STRAT)
cross("LONG");                       check("BUY cross opens LONG", pos() == "LONG", pos())
cross("SHORT", 99.9);                check("SELL cross while LONG is ignored (still LONG)", pos() == "LONG" and last_status()["status"] == "IGNORED", dict(last_status()))
app.check_risk({S: 101.5});          check("TP closes the LONG", pos() is None, pos())
check("LONG side is locked after TP", app.get_lock(S) == "LONG", app.get_lock(S))
cross("LONG", 101.0);                check("new BUY cross while locked is skipped", pos() is None and "DIRECTION LOCK" in (last_status()["note"] or ""), dict(last_status()))
check("lock still LONG after skipped BUY", app.get_lock(S) == "LONG")
cross("SHORT", 100.0);               check("SELL cross unlocks and opens SHORT", pos() == "SHORT" and app.get_lock(S) is None, (pos(), app.get_lock(S)))
cross("LONG", 100.5);                check("BUY cross while SHORT is ignored", pos() == "SHORT" and last_status()["status"] == "IGNORED", dict(last_status()))
app.check_risk({S: 98.0});           check("TP closes the SHORT", pos() is None and app.get_lock(S) == "SHORT", (pos(), app.get_lock(S)))
cross("SHORT", 98.0);                check("new SELL cross while locked is skipped", pos() is None, pos())
cross("LONG", 99.0);                 check("BUY cross unlocks and opens LONG again", pos() == "LONG", pos())
app.check_risk({S: 97.0});           check("stop loss also locks the side", pos() is None and app.get_lock(S) == "LONG", (pos(), app.get_lock(S)))
app.apply_settings({"exit_mode": "reverse"});  check("changing exit mode preserves persistent direction lock", app.get_lock(S) == "LONG", app.get_lock(S))
cross("SHORT", 96.0);                check("opposite confirmed cross unlocks under reverse mode", pos() == "SHORT" and app.get_lock(S) is None, (pos(), app.get_lock(S)))
app.check_risk({S: 94.0});             check("reverse-mode TP/SL close also persists direction lock", pos() is None and app.get_lock(S) == "SHORT", (pos(), app.get_lock(S)))
app.apply_settings({"exit_mode": "both"})
cross("LONG", 94.0);                 check("both mode opposite cross unlocks and opens LONG", pos() == "LONG" and app.get_lock(S) is None, (pos(), app.get_lock(S)))
app.check_risk({S: 95.0});             check("both-mode TP close persists LONG lock", pos() is None and app.get_lock(S) == "LONG", (pos(), app.get_lock(S)))
app.evaluate_filters = lambda *args, **kwargs: (False, "MTF test blocked")
cross("SHORT", 95.0);                check("opposite cross unlocks but MTF block prevents entry", pos() is None and app.get_lock(S) is None and last_status()["status"] == "SKIPPED", (pos(), app.get_lock(S), dict(last_status())))
sys.exit(1 if FAILS else 0)
