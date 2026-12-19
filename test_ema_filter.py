"""Offline tests: EMA(100) location filter (counter / with trend, own timeframe) + configurable entry timeframe. Run: python test_ema_filter.py"""
import os, sys, tempfile
os.environ["LOCK_STRATEGY_TF"] = "1"          # production default: other filters removed, 1m/3m pinned to 5m Supertrend
TMP = tempfile.mkdtemp()
os.environ.update(DB_PATH=os.path.join(TMP, "t.db"), PAPER_START_BALANCE="1000", LEVERAGE="20")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
fails = []
def check(name, ok, info=""):
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f"   -> {info}"))
    if not ok: fails.append(name)

def series(n, start, step):                      # n closed candles, price walks linearly
    return [{"time": 1000 + i * 180, "open": start + i * step, "high": start + i * step + .1, "low": start + i * step - .1,
             "close": start + i * step, "vol": 1} for i in range(n)]
app.CURRENT_TF.update(key="Min3", label="3m")
fs = app.get_filter_settings()
check("defaults: EMA filter OFF, period 100, tf auto, mode counter", (fs["ema_filter"], fs["ema_filter_period"], fs["ema_filter_tf"], fs["ema_filter_mode"]) == (False, 100, "auto", "counter"), fs)

# settings API
code, r = app.apply_settings({"ema_filter": True, "ema_filter_period": 50, "ema_filter_tf": "Min15", "ema_filter_mode": "with"})
fs = app.get_filter_settings()
check("API saves EMA filter settings", code == 200 and fs["ema_filter"] and fs["ema_filter_period"] == 50 and fs["ema_filter_tf"] == "Min15" and fs["ema_filter_mode"] == "with", (code, r))
check("API rejects bad mode", app.apply_settings({"ema_filter_mode": "x"})[0] == 400)
check("API rejects bad tf", app.apply_settings({"ema_filter_tf": "Min7"})[0] == 400)
check("API rejects bad period", app.apply_settings({"ema_filter_period": 1})[0] == 400)
app.apply_settings({"ema_filter_period": 100, "ema_filter_tf": "auto", "ema_filter_mode": "counter"})
fs = app.get_filter_settings()

# price falling -> price below EMA100
down = series(200, 200, -0.5); up = series(200, 100, 0.5)
p_dn, p_up = down[-1]["close"], up[-1]["close"]
ok, t = app.ema_trend_check("X_USDT", "LONG", down, p_dn, fs);  check("counter: price BELOW EMA100 -> LONG allowed", ok, t)
ok, t = app.ema_trend_check("X_USDT", "SHORT", down, p_dn, fs); check("counter: price BELOW EMA100 -> SHORT blocked", not ok, t)
ok, t = app.ema_trend_check("X_USDT", "SHORT", up, p_up, fs);   check("counter: price ABOVE EMA100 -> SHORT allowed", ok, t)
ok, t = app.ema_trend_check("X_USDT", "LONG", up, p_up, fs);    check("counter: price ABOVE EMA100 -> LONG blocked", not ok, t)
fw = dict(fs, ema_filter_mode="with")
ok, t = app.ema_trend_check("X_USDT", "LONG", up, p_up, fw);    check("with-trend: ABOVE -> LONG allowed", ok, t)
ok, t = app.ema_trend_check("X_USDT", "SHORT", up, p_up, fw);   check("with-trend: ABOVE -> SHORT blocked", not ok, t)
ok, t = app.ema_trend_check("X_USDT", "LONG", series(50, 100, .1), 105, fs); check("too few candles -> blocked with reason", not ok and "not enough" in t, t)

# own timeframe: fetches another timeframe's closed candles
calls = []
def fake_fetch(sym, tf, count):
    calls.append((sym, tf, count)); return up
app.fetch_closed_candles = fake_fetch
fx = dict(fs, ema_filter_tf="Min15")
ok, t = app.ema_trend_check("X_USDT", "LONG", down, p_dn, fx)
check("EMA timeframe 15m uses 15m candles (not the entry candles)", calls and calls[0][1] == "Min15" and ok, (calls, t))
calls.clear()
app.ema_trend_check("X_USDT", "LONG", down, p_dn, fs)
check("auto = entry timeframe, no extra download", not calls)

# entry timeframe configurable
code, _ = app.apply_settings({"timeframe": "Min15"})
check("entry timeframe can be changed to 15m", code == 200 and app.get_config()[1] == "Min15")
app.CURRENT_TF.update(key="Min15", label="15m")
check("15m entry: Supertrend follows default map (1h), not pinned to 5m", app.get_filter_settings()["supertrend_timeframe"] in ("", "Min60"), app.get_filter_settings()["supertrend_timeframe"])
check("15m entry: custom Supertrend tf accepted", app.apply_settings({"supertrend_timeframe": "Min30"})[0] == 200 and app.get_filter_settings()["supertrend_timeframe"] == "Min30")
check("15m entry: Supertrend tf must be higher", app.apply_settings({"supertrend_timeframe": "Min5"})[0] == 400)
app.apply_settings({"timeframe": "Min3"}); app.CURRENT_TF.update(key="Min3", label="3m")
check("3m entry: Supertrend pinned to 5m", app.get_filter_settings()["supertrend_timeframe"] == "Min5")

# ATR levels for a 15m entry use the 15m ATR
seen = []
app.fetch_confirmed_htf = lambda s, i: (seen.append(i) or [1] * 30)
app.atr_value = lambda c, p=14: 1.0
app.CURRENT_TF.update(key="Min15", label="15m")
app.five_minute_levels("X_USDT", "LONG", 100, {"exit_mode": "both", "tp_rr": .9, "tp_multiplier": 1})
check("15m entry: ATR taken from 15m candles", seen == ["Min15"], seen)
app.CURRENT_TF.update(key="Min3", label="3m"); seen.clear()
app.five_minute_levels("X_USDT", "LONG", 100, {"exit_mode": "both", "tp_rr": .9, "tp_multiplier": 1})
check("3m entry: ATR taken from 5m candles", seen == ["Min5"], seen)
print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
