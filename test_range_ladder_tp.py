"""Range-ladder TP: target = setup-TF range edge; a broken / too-close range moves up to the next timeframe (5M -> 15M -> 1H)."""
import app

def mk(lo, hi, n=100):
    return [{"time": i * 60, "open": lo, "high": hi, "low": lo, "close": (lo + hi) / 2, "vol": 1} for i in range(n)]

RANGES = {"Min5": mk(95, 101), "Min15": mk(90, 110), "Min60": mk(80, 130), "Hour4": mk(50, 200)}
app.fetch_closed_candles = lambda sym, tf, n, as_of=None: RANGES[tf]
app.setup_tf = lambda: "Min5"
app.macro_tf = lambda: "Min60"
ok = True
def check(name, cond):
    global ok
    print(("PASS " if cond else "FAIL ") + name); ok &= bool(cond)

check("scalp/intraday ladder 5M,15M,1H", app.tp_ladder_tfs() == ["Min5", "Min15", "Min60"])
app.macro_tf = lambda: "Hour4"; app.setup_tf = lambda: "Min15"
check("swing ladder 15M,1H,4H", app.tp_ladder_tfs() == ["Min15", "Min60", "Hour4"])
app.macro_tf = lambda: "Min60"; app.setup_tf = lambda: "Min5"

# LONG entry 99, risk 1.0: 5M high 101 -> reward 2 (R:R 2) => 5M target
r = app.range_ladder_tp("X_USDT", "LONG", 99.0, 1.0)
check("5M range high is the first target", r and r[0] == 101 and "5m" in r[1])
# 5M high already broken (price 102 > 101) -> 15M high 110
r = app.range_ladder_tp("X_USDT", "LONG", 102.0, 1.0)
check("broken 5M -> 15M target", r and r[0] == 110 and "15m" in r[1])
# 15M broken as well -> 1H high 130
r = app.range_ladder_tp("X_USDT", "LONG", 111.0, 1.0)
check("broken 15M -> 1H target", r and r[0] == 130 and "1h" in r[1].lower())
# too close (R:R < 1) is skipped: entry 100.5, risk 1.0, 5M high 101 pays 0.5R -> 15M
r = app.range_ladder_tp("X_USDT", "LONG", 100.5, 1.0)
check("too-close 5M skipped", r and r[0] == 110)
# SHORT mirrors with range lows
r = app.range_ladder_tp("X_USDT", "SHORT", 97.0, 1.0)
check("SHORT uses range low", r and r[0] == 95)
r = app.range_ladder_tp("X_USDT", "SHORT", 94.0, 1.0)
check("SHORT broken 5M -> 15M low", r and r[0] == 90)
# nothing ahead on any rung -> None (ATR fallback)
r = app.range_ladder_tp("X_USDT", "LONG", 140.0, 1.0)
check("no rung ahead -> fallback", r is None)
print("ALL PASSED" if ok else "FAILED"); raise SystemExit(0 if ok else 1)
