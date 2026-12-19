"""Offline tests: trading styles (Scalp / Intraday / Swing) + automatic multi-timeframe Wyckoff gate; EMA100 filter removed.
Run: python test_mtf_wyckoff.py"""
import os, sys, tempfile
os.environ["LOCK_STRATEGY_TF"] = "1"
TMP = tempfile.mkdtemp()
os.environ.update(DB_PATH=os.path.join(TMP, "t.db"), PAPER_START_BALANCE="1000", LEVERAGE="20")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
# Main-timeframe direction-lock behaviour is covered separately in test_main_veto.py.
app.MAIN_TREND_VETO = False
fails = []
def check(name, ok, info=""):
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f"   -> {info}"))
    if not ok: fails.append(name)

def candle(i, o, h, l, c):
    return {"time": 1000 + i * 60, "open": o, "high": h, "low": l, "close": c, "vol": 1}

def ranged(n=34):
    """n candles oscillating inside a 100..102 range."""
    out = []
    for i in range(n):
        lo, hi = (100.0, 101.2) if i % 2 == 0 else (100.8, 102.0)
        out.append(candle(i, lo + .2, hi, lo, hi - .2))
    return out

def with_spring():
    c = ranged(33)
    c.append(candle(33, 100.6, 100.9, 99.2, 100.7))     # sweeps below 100, closes back inside the range
    return c

def with_upthrust():
    c = ranged(33)
    c.append(candle(33, 101.4, 102.9, 101.2, 101.5))    # sweeps above 102, closes back inside the range
    return c

def trend(n, start, step):
    return [candle(i, start + i * step, start + i * step + .1, start + i * step - .1, start + i * step) for i in range(n)]

CALLS = []
DATA = {}
def fake_fetch(sym, tf, count):
    CALLS.append(tf)
    return DATA[tf]
app.fetch_closed_candles = fake_fetch
app.CURRENT_STRAT.update(fast=2, slow=6)

# ---- styles and settings
check("styles: scalp/intraday/swing exist", set(app.TRADE_STYLES) == {"scalp", "intraday", "swing"})
check("styles: scalp 15m/5m/1m", app.TRADE_STYLES["scalp"][1:] == ("Min15", "Min5", "Min1"))
check("styles: intraday 1h/15m/1m", app.TRADE_STYLES["intraday"][1:] == ("Min60", "Min15", "Min1"))
check("styles: swing 4h/1h/1m", app.TRADE_STYLES["swing"][1:] == ("Hour4", "Min60", "Min1"))
check("default style is intraday", app.get_trade_style() == "intraday", app.get_trade_style())
fs = app.get_filter_settings()
check("EMA100 filter is OFF", fs["ema_filter"] is False, fs)
code, r = app.apply_settings({"trade_style": "scalp"})
check("API saves scalp and moves timeframe to 1m", code == 200 and app.get_trade_style() == "scalp" and app.get_config()[1] == "Min1", (code, r.get("error") if isinstance(r, dict) else r))
code, r = app.apply_settings({"trade_style": "swing"})
check("API saves swing and moves timeframe to 1m", code == 200 and app.get_config()[1] == "Min1", (code, app.get_config()))
code, r = app.apply_settings({"trade_style": "intraday"})
check("API saves intraday and moves timeframe to 1m", code == 200 and app.get_config()[1] == "Min1", (code, app.get_config()))
check("API payload lists trade styles", r.get("trade_style") == "intraday" and len(r.get("trade_styles", [])) == 3, r.get("trade_styles"))
check("API rejects unknown style", app.apply_settings({"trade_style": "yolo"})[0] == 400)
code, _ = app.apply_settings({"trade_style": "intraday", "timeframe": "Min30"})
check("explicit timeframe wins over the style trigger", code == 200 and app.get_config()[1] == "Min30", app.get_config())
app.apply_settings({"trade_style": "intraday"})

check("default Wyckoff mode is both (trend + Reversal Sniper)", app.get_wyckoff_mode() == "both", app.get_wyckoff_mode())
check("main trend timeframe is 1h", app.MAIN_TREND_TF == "Min60", app.MAIN_TREND_TF)
check("API rejects unknown Wyckoff mode", app.apply_settings({"wyckoff_mode": "x"})[0] == 400)
code, r = app.apply_settings({"wyckoff_mode": "reversal"})
check("API saves reversal mode", code == 200 and app.get_wyckoff_mode() == "reversal" and r.get("wyckoff_mode") == "reversal", (code, r.get("wyckoff_mode")))
# the following checks cover the older reversal mode (Spring / Upthrust / breakout)
# ---- intraday gate: structure 1h, check 15m
up15, dn15 = trend(80, 100, .1), trend(80, 110, -.1)
DATA.update(Min60=with_spring(), Min15=up15)
CALLS.clear(); ok, why = app.mtf_wyckoff_check("X_USDT", "LONG")
check("intraday: 1h Spring + 15m EMA up -> LONG allowed", ok, why)
check("intraday: reads 1h and 15m only (no EMA100 / 100-candle requirement)", list(dict.fromkeys(CALLS)) == ["Min60", "Min15"], CALLS)   # 1h is also read once by the 1h veto (cached in production)
check("intraday: note names the Wyckoff event", "Spring" in why, why)
ok, why = app.mtf_wyckoff_check("X_USDT", "SHORT")
check("intraday: bullish Spring blocks SHORT", not ok, why)

DATA.update(Min60=with_upthrust(), Min15=dn15)
ok, why = app.mtf_wyckoff_check("X_USDT", "SHORT")
check("intraday: 1h Upthrust + 15m EMA down -> SHORT allowed", ok, why)
ok, why = app.mtf_wyckoff_check("X_USDT", "LONG")
check("intraday: bearish Upthrust blocks LONG", not ok, why)

DATA.update(Min60=with_spring(), Min15=dn15)
ok, why = app.mtf_wyckoff_check("X_USDT", "LONG")
check("intraday: Spring but 15m EMA down -> LONG blocked", not ok and "15m check" in why, why)

DATA.update(Min60=ranged(34), Min15=up15)
ok, why = app.mtf_wyckoff_check("X_USDT", "LONG")
check("intraday: plain range, no Wyckoff event -> blocked", not ok and "structure" in why, why)

DATA.update(Min60=ranged(10), Min15=up15)
ok, why = app.mtf_wyckoff_check("X_USDT", "LONG")
check("intraday: too few 1h candles -> blocked, no crash", not ok, why)

# ---- style changes the timeframes that are read
app.apply_settings({"trade_style": "swing"})
DATA.update(Hour4=with_spring(), Min60=up15)
CALLS.clear(); ok, why = app.mtf_wyckoff_check("X_USDT", "LONG")
check("swing: reads 4h structure + 1h check", ok and set(CALLS) == {"Hour4", "Min60"}, (ok, why, CALLS))
app.apply_settings({"trade_style": "scalp"})
DATA.update(Min15=with_upthrust(), Min5=dn15)
CALLS.clear(); ok, why = app.mtf_wyckoff_check("X_USDT", "SHORT")
check("scalp: reads 15m structure + 5m check", ok and set(CALLS) == {"Min15", "Min5"}, (ok, why, CALLS))   # + the 1h veto read

# ---- the scan filter entry point uses the new gate only
app.apply_settings({"trade_style": "intraday"})
DATA.update(Min60=with_spring(), Min15=up15)
passed, note = app.evaluate_filters("X_USDT", "LONG", [{"vol": 1}], 101, 100, 100)
check("evaluate_filters: Wyckoff gate decides entry", passed, note)
check("no EMA100 wording in the decision note", "EMA100" not in note, note)
DATA.update(Min60=ranged(34))
passed, note = app.evaluate_filters("X_USDT", "LONG", [{"vol": 1}], 101, 100, 100)
check("evaluate_filters: blocks without Wyckoff", not passed and "EMA100" not in note, note)
check("ema_trend_check is gone", not hasattr(app, "ema_trend_check"))


# ---- structure SL / TP (SL beyond the Wyckoff wick, TP at the far side of the range)
app.apply_settings({"trade_style": "intraday"})
DATA.update(Min60=with_spring(), Min15=up15)
app.CURRENT_STRAT["exit_mode"] = "tp"   # MIN_RR applies only when the TP is an exit
sl, tp, note = app.structure_trade_levels("X_USDT", "LONG", 100.7)
check("structure: default MIN_RR=2 skips a target that is too close", sl is None and "too close" in note, (sl, tp, note))
app.CURRENT_STRAT["exit_mode"] = "reverse"
app.MIN_RR = 0.5
sl, tp, note = app.structure_trade_levels("X_USDT", "LONG", 100.7)
check("structure: LONG SL is beyond the Spring wick (99.2)", sl is not None and sl < 99.2, (sl, note))
check("structure: LONG TP is the range high (102)", tp is not None and abs(tp - 102.0) < 1e-9, (tp, note))
DATA.update(Min60=with_upthrust(), Min15=dn15)
sl, tp, note = app.structure_trade_levels("X_USDT", "SHORT", 101.5)
check("structure: SHORT SL is beyond the Upthrust wick (102.9)", sl is not None and sl > 102.9, (sl, note))
check("structure: SHORT TP is the range low (100)", tp is not None and abs(tp - 100.0) < 1e-9, (tp, note))
app.STRUCT_SL_MAX_PCT = 1.0
sl, tp, note = app.structure_trade_levels("X_USDT", "SHORT", 101.5)
check("structure: SL farther than the cap skips the trade", sl is None and "too far" in note, (sl, note))
app.STRUCT_SL_MAX_PCT = 4.0
DATA.update(Min60=ranged(10))
sl, tp, note = app.structure_trade_levels("X_USDT", "LONG", 100.7)
check("structure: no Wyckoff data -> skipped, no crash", sl is None, note)

# ---- end to end: an entry stores the structure SL on the position
DATA.update(Min60=with_spring(), Min15=up15)
app.apply_settings({"trade_style": "intraday", "exit_mode": "both"})
app.CURRENT_STRAT.update(app.get_strategy()); app.CURRENT_TF.update(key="Min5", label="5m")
try:
    app.process_signal("X_USDT", "LONG", 1234, 101, 100, 1, 100.7, True, "ok")
    with app.db() as c:
        row = c.execute("SELECT * FROM positions WHERE symbol='X_USDT'").fetchone()
        sig = c.execute("SELECT status, note FROM signals WHERE symbol='X_USDT' ORDER BY id DESC LIMIT 1").fetchone()
    check("e2e: position opened with SL below the wick and TP at the range high",
          row is not None and row["sl_level"] < 99.2 and abs(row["tp_price"] - 102.0) < 1e-9, (dict(row) if row else None, dict(sig) if sig else None))
except Exception as exc:
    check("e2e: process_signal ran", False, repr(exc))


# ---- TREND mode: Wyckoff trend (Markup / Markdown) per timeframe, 1h main, Spring / Upthrust never an entry
def zig(n, up=True, start=100.0):
    """Zig-zag trend: 6 steps with the trend, 3 steps against it (higher highs + higher lows, or the mirror image)."""
    out, price, d = [], start, 1 if up else -1
    for i in range(n):
        step = d * 1.0 if i % 9 < 6 else -d * 0.7
        o, price = price, price + step
        out.append(candle(i, o, max(o, price) + .15, min(o, price) - .15, price))
    return out
UPT, DNT = zig(90, True), zig(90, False, 160)
tr, ph, info = app.wyckoff_trend(UPT)
check("trend: zig-zag up is Markup", tr == "UP" and ph == "Markup", (tr, ph))
tr, ph, info_dn = app.wyckoff_trend(DNT)
check("trend: zig-zag down is Markdown", tr == "DOWN" and ph == "Markdown", (tr, ph))
tr, ph, _ = app.wyckoff_trend(ranged(60))
check("trend: sideways range is Accumulation/Distribution (no trend)", tr == "RANGE", (tr, ph))
tr, ph, _ = app.wyckoff_trend(with_spring())
check("trend: a Spring alone is not a trend", tr != "UP", (tr, ph))
tr, ph, _ = app.wyckoff_trend(ranged(10))
check("trend: too few candles -> None, no crash", tr is None, (tr, ph))

app.apply_settings({"wyckoff_mode": "trend", "trade_style": "intraday"})
DATA.clear(); DATA.update(Min60=UPT, Min15=UPT)
CALLS.clear(); ok, why = app.mtf_wyckoff_check("X_USDT", "LONG")
check("trend: 1h + 15m Markup -> BUY allowed", ok and "Markup" in why, why)
check("trend: main 1h is read first", CALLS[0] == "Min60", CALLS)
ok, why = app.mtf_wyckoff_check("X_USDT", "SHORT")
check("trend: Markup blocks SELL", not ok and ("main 1h" in why or "VETO" in why), why)
DATA.update(Min60=DNT, Min15=DNT)
ok, why = app.mtf_wyckoff_check("X_USDT", "SHORT")
check("trend: 1h + 15m Markdown -> SELL allowed", ok and "Markdown" in why, why)
DATA.update(Min60=DNT, Min15=UPT)
ok, why = app.mtf_wyckoff_check("X_USDT", "LONG")
check("trend: 1h Markdown blocks BUY even if 15m is up", not ok and ("main 1h" in why or "VETO" in why), why)
DATA.update(Min60=UPT, Min15=DNT)
ok, why = app.mtf_wyckoff_check("X_USDT", "LONG")
check("trend: 15m against the 1h trend blocks BUY", not ok and "15m" in why, why)
DATA.update(Min60=with_spring(), Min15=UPT)
ok, why = app.mtf_wyckoff_check("X_USDT", "LONG")
check("trend: Spring on 1h does NOT open a BUY", not ok, why)
DATA.update(Min60=with_upthrust(), Min15=DNT)
ok, why = app.mtf_wyckoff_check("X_USDT", "SHORT")
check("trend: Upthrust on 1h does NOT open a SELL", not ok, why)
app.apply_settings({"trade_style": "swing"})
DATA.update(Hour4=UPT, Min60=UPT)
CALLS.clear(); ok, why = app.mtf_wyckoff_check("X_USDT", "LONG")
check("trend swing: 1h main + 4h structure, 1h not read twice", ok and set(CALLS) == {"Hour4", "Min60"} and CALLS.count("Hour4") == 1, (ok, why, CALLS))   # 1h read by the veto + trend check, cached in production
app.apply_settings({"trade_style": "intraday"})

# trend SL / TP: SL beyond the last swing, TP at the previous swing (or projected leg)
app.MIN_RR = 0.5
DATA.clear(); DATA.update(Min60=UPT, Min15=UPT)
_t, _p, inf = app.wyckoff_trend(UPT)
price = UPT[-1]["close"]
sl, tp, note = app.structure_trade_levels("X_USDT", "LONG", price)
check("trend levels: LONG SL is below the last swing low", sl is not None and sl < inf["swing_low"], (sl, inf, note))
check("trend levels: LONG TP is above entry", tp is not None and tp > price, (tp, price))
DATA.update(Min60=DNT)
_t, _p, inf = app.wyckoff_trend(DNT)
price = DNT[-1]["close"]
sl, tp, note = app.structure_trade_levels("X_USDT", "SHORT", price)
check("trend levels: SHORT SL is above the last swing high", sl is not None and sl > inf["swing_high"], (sl, inf, note))
check("trend levels: SHORT TP is below entry", tp is not None and tp < price, (tp, price))
app.MIN_RR = 2.0
sl, tp, note = app.structure_trade_levels("X_USDT", "SHORT", price)
check("trend levels: MIN_RR is enforced", sl is None or (price - tp) / (sl - price) >= 2.0, (sl, tp, note))


# ---- Reversal Sniper + trend together (mode "both", the default)
app.apply_settings({"wyckoff_mode": "both", "trade_style": "intraday"})
check("API saves mode both", app.get_wyckoff_mode() == "both")
app.MIN_RR = 0.5
DATA.clear(); DATA.update(Min60=with_spring(), Min15=up15)
path, note = app.entry_path("X_USDT", "LONG")
check("sniper: 1h Spring + 15m up -> LONG via the Reversal Sniper", path == "reversal" and "Reversal sniper" in note and "Spring" in note, (path, note))
sl, tp, lvl = app.structure_trade_levels("X_USDT", "LONG", 100.7)
check("sniper: SL is beyond the Spring wick, TP at the range high", sl is not None and sl < 99.2 and abs(tp - 102.0) < 1e-9, (sl, tp, lvl))
DATA.update(Min60=with_upthrust(), Min15=dn15)
path, note = app.entry_path("X_USDT", "SHORT")
check("sniper: 1h Upthrust + 15m down -> SHORT via the Reversal Sniper", path == "reversal" and "Upthrust" in note, (path, note))
sl, tp, lvl = app.structure_trade_levels("X_USDT", "SHORT", 101.5)
check("sniper: SHORT SL beyond the Upthrust wick, TP at the range low", sl is not None and sl > 102.9 and abs(tp - 100.0) < 1e-9, (sl, tp, lvl))
DATA.update(Min60=UPT, Min15=UPT)
path, note = app.entry_path("X_USDT", "LONG")
check("both: a clean Markup uses the trend rule", path == "trend", (path, note))
price = UPT[-1]["close"]
sl, tp, lvl = app.structure_trade_levels("X_USDT", "LONG", price)
_t, _p, inf = app.wyckoff_trend(UPT)
check("both: trend trade gets the swing-low SL", sl is not None and sl < inf["swing_low"], (sl, inf, lvl))
DATA.update(Min60=ranged(34), Min15=UPT)
path, note = app.entry_path("X_USDT", "LONG")
check("both: no trend and no Spring -> blocked, note shows both reasons", path is None and "trend:" in note and "sniper:" in note, (path, note))
DATA.update(Min60=with_spring(), Min15=dn15)
path, note = app.entry_path("X_USDT", "LONG")
check("sniper: Spring but the 15m EMA still down -> not ready yet", path is None, (path, note))
app.apply_settings({"wyckoff_mode": "trend"})
DATA.update(Min60=with_spring(), Min15=up15)
path, _ = app.entry_path("X_USDT", "LONG")
check("trend-only mode still ignores a Spring", path is None, path)
app.apply_settings({"wyckoff_mode": "reversal"})
path, _ = app.entry_path("X_USDT", "LONG")
check("reversal-only mode takes the Spring", path == "reversal", path)
app.MIN_RR = 2.0
app.apply_settings({"wyckoff_mode": "both"})

print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
