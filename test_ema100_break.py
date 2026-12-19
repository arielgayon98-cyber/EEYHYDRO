"""Offline tests: 1m EMA100 break trigger (EMA cross arms the signal, 1m close beyond EMA100 fires it).
Run: python test_ema100_break.py"""
import os, sys, tempfile
TMP = tempfile.mkdtemp()
os.environ.update(DB_PATH=os.path.join(TMP, "t.db"), PAPER_START_BALANCE="1000", LEVERAGE="20")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
fails = []
def check(name, ok, info=""):
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f"   -> {info}"))
    if not ok: fails.append(name)

def mk(closes):
    return [{"time": 1000 + i * 60, "open": c, "high": c + .1, "low": c - .1, "close": c, "vol": 1} for i, c in enumerate(closes)]

def run(closes, start=110):
    """Feed candle by candle like the scanner; returns list of (index, cross, fire)."""
    pend, ev = None, []
    for n in range(start, len(closes) + 1):
        pend, cross, fire = app.ema100_break_step(pend, mk(closes[:n]), 2, 6)
        if cross or fire:
            ev.append((n - 1, cross, fire))
    return ev

# 120 flat candles at 100, a dip to 98 (EMA2 under EMA6), then a recovery: cross up happens BELOW EMA100, break later
base = [100.0] * 110
up = base + [98, 98, 98, 98, 98, 98, 98.5, 99.2, 99.6, 99.9, 100.4, 101.0, 101.5]
ev = run(up)
cross_up = [e for e in ev if e[1] == "LONG"]
fire_up = [e for e in ev if e[2] == "LONG"]
check("BUY: the cross alone does not open", bool(cross_up) and (not fire_up or fire_up[0][0] > cross_up[0][0]), ev)
check("BUY: fires on the first close above EMA100", len(fire_up) == 1, ev)
if fire_up:
    ema100 = app.ema(up[:fire_up[0][0] + 1], 100)[-1]
    check("BUY: fire candle closes above EMA100, previous waiting candle did not", up[fire_up[0][0]] > ema100 and up[fire_up[0][0] - 1] <= app.ema(up[:fire_up[0][0]], 100)[-1], (up[fire_up[0][0]], ema100))

down = base + [102, 102, 102, 102, 102, 102, 101.5, 100.8, 100.4, 100.1, 99.6, 99.0, 98.5]
ev = run(down)
cross_dn = [e for e in ev if e[1] == "SHORT"]
fire_dn = [e for e in ev if e[2] == "SHORT"]
check("SELL: cross arms, close below EMA100 fires once", len(cross_dn) >= 1 and len(fire_dn) == 1 and fire_dn[0][0] >= cross_dn[0][0], ev)

# expiry: cross up but price stays under EMA100 for more than the wait window
stuck = base + [96] * 8 + [96.5, 97, 97.5] + [97.6] * 30
ev = run(stuck)
check("Expiry: no BUY fire when EMA100 is never broken within the wait window", not [e for e in ev if e[2] == "LONG"], ev)

# opposite cross replaces an armed signal
flip = base + [98] * 6 + [98.6, 99.0] + [97] * 6
pend = None
armed = None
for n in range(110, len(flip) + 1):
    pend, cross, fire = app.ema100_break_step(pend, mk(flip[:n]), 2, 6)
    if cross == "LONG": armed = "LONG"
    if cross == "SHORT": armed = "SHORT"
check("Opposite cross re-arms the other way", armed == "SHORT" and (pend is None or pend["signal"] == "SHORT"), (armed, pend))

# default + API
check("default is ON", app.get_ema100_break() is True)
code, r = app.apply_settings({"ema100_break": False})
check("API turns it OFF", code == 200 and app.get_ema100_break() is False, (code, r))
code, r = app.apply_settings({"ema100_break": "yes"})
check("API rejects non-boolean", code == 400, (code, r))
app.apply_settings({"ema100_break": True})
check("payload exposes ema100_break", app.strategy_payload().get("ema100_break") is True)

# handle_signal wiring: block_note only closes an opposite position and never opens
with app.db() as c:
    c.execute("DELETE FROM positions")
app.CURRENT_STRAT.update(app.get_strategy())
closed = mk([100.0] * 120)
app.handle_signal("TEST_USDT", "LONG", closed, 100.0, 100.0, block_note="waiting")
with app.db() as c:
    n = c.execute("SELECT COUNT(*) n FROM positions").fetchone()["n"]
    st = c.execute("SELECT status FROM signals WHERE symbol='TEST_USDT'").fetchone()
check("block_note never opens a position", n == 0 and st and st["status"] == "SKIPPED", (n, dict(st) if st else st))

# live cross on the forming higher-timeframe candle
c5 = mk([100.0] * 20 + [99.0, 98.0])                       # fast below slow
rel, x = app.live_cross(None, c5, 2, 6)
check("live cross: first look stores state, no signal", rel == "DOWN" and x is None, (rel, x))
c5b = mk([100.0] * 20 + [99.0, 98.0, 101.5])               # last candle still forming, price jumps -> fast above slow
rel, x = app.live_cross(rel, c5b, 2, 6)
check("live cross: BUY fires on the forming candle", rel == "UP" and x == "LONG", (rel, x))
rel, x = app.live_cross(rel, c5b, 2, 6)
check("live cross: no repeat while the side is unchanged", x is None, x)
rel, x = app.live_cross(rel, mk([100.0] * 20 + [99.0, 98.0, 101.5, 97.0]), 2, 6)
check("live cross: SELL on the reverse flip", x == "SHORT", (rel, x))
# live cross arms, 1m EMA100 close fires
one = mk([100.0] * 110 + [100.5, 101.0])
pend, cr, fire = app.ema100_break_step(None, one, 2, 6, cross_override=True, cross="LONG")
check("higher-TF live cross arms and the 1m close above EMA100 fires BUY", cr == "LONG" and fire == "LONG", (pend, cr, fire))
pend, cr, fire = app.ema100_break_step(None, mk([100.0] * 110 + [99.0, 98.5]), 2, 6, cross_override=True, cross="LONG")
check("armed BUY waits while the 1m close is under EMA100", fire is None and pend and pend["signal"] == "LONG", (pend, fire))

print("\nFAILED: " + ", ".join(fails) if fails else "\nALL PASSED")
sys.exit(1 if fails else 0)
