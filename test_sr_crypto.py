"""Offline tests: crypto-only universe + support/resistance.   python test_sr_crypto.py"""
import os; os.environ["LOCK_STRATEGY_TF"]="0"
import os, sys, tempfile
TMP = tempfile.mkdtemp()
os.environ.update(DB_PATH=os.path.join(TMP, "t.db"), DISABLE_BACKGROUND_BOT="true", SIGNAL_TIMEFRAME="Min15",
                  EMA_FAST="5", EMA_SLOW="10", BTC_FILTER="false", SUPERTREND_FILTER="false")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
fails = 0
def check(name, ok, extra=""):
    global fails
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f"  -> {extra}"))
    fails += (not ok)

# ---- crypto only ----
check("BTC kept", app.non_crypto_reason("BTC_USDT", {}) == "")
check("TSLA blocked", app.non_crypto_reason("TSLA_USDT", {}) != "")
check("EURUSD blocked", app.non_crypto_reason("EURUSD_USDT", {}) != "")
check("XAU blocked", app.non_crypto_reason("XAU_USDT", {}) != "")
check("META (also a crypto ticker) is NOT blocked by name", app.non_crypto_reason("META_USDT", {}) == "")
check("MEXC stock sector tag blocked", app.non_crypto_reason("ZZZ_USDT", {"plates": ["mc-trade-zone-stock"]}) != "")
check("MEXC tradfi label blocked", app.non_crypto_reason("ZZZ_USDT", {"type_label": 1}) != "")
check("crypto sector tag kept", app.non_crypto_reason("ZZZ_USDT", {"plates": ["mc-trade-zone-pow"]}) == "")
tick = [{"symbol": s, "lastPrice": "10", "riseFallRate": str(r), "amount24": "1000"} for s, r in
        (("BTC_USDT", .01), ("TSLA_USDT", .5), ("ETH_USDT", .02), ("ZZZ_USDT", .9), ("XAU_USDT", .3))]
info = {"ZZZ_USDT": {"state": 0, "plates": ["mc-trade-zone-stock"]}}
uni = [s for s, _ in app.rank_system_universe(tick, info, "gainers", 50)]
check("system universe is crypto only", sorted(uni) == ["BTC_USDT", "ETH_USDT"], uni)

# ---- S&R ----
def cd(i, o, h, l, c): return {"time": 1000 + i * 900, "open": o, "high": h, "low": l, "close": c, "vol": 100.0}
pv = app.pivot_levels(cd(0, 10, 12, 8, 10))
check("pivot P/R1/S1", abs(pv["P"] - 10) < 1e-9 and abs(pv["R1"] - 12) < 1e-9 and abs(pv["S1"] - 8) < 1e-9, pv)
check("pivot R2/S2/R3/S3", pv["R2"] == 14 and pv["S2"] == 6 and pv["R3"] == 16 and pv["S3"] == 4, pv)
closed = [cd(i, 100, 101, 99, 100) for i in range(30)]
closed[-1] = cd(29, 100, 101, 99, 100.0)     # pivot basis: last closed candle -> P=100, R1=101, S1=99
fs = dict(app.FILTER_DEFAULTS, sr_filter=True, sr_mode="warn", sr_source="pivot", sr_near_atr=0.2)
st, note = app.sr_check(closed, "LONG", 100.9, fs)
check("LONG right under R1 -> block", st == "block" and "resistance" in note, note)
st, note = app.sr_check(closed, "LONG", 100.5, fs)
check("LONG in open space -> ok", st == "ok", note)
st, note = app.sr_check(closed, "SHORT", 99.1, fs)
check("SHORT right above S1 -> block", st == "block" and "support" in note, note)
st, note = app.sr_check(closed, "LONG", 99.1, fs)
check("LONG right above S1 (near support) -> confirm", st == "confirm" and "support" in note, note)
st, note = app.sr_check(closed, "SHORT", 100.9, fs)
check("SHORT right under R1 (near resistance) -> confirm", st == "confirm", note)
# repaint safety: pivots use ONLY the passed closed candles (forming candle is never in `closed`)
a = app.sr_levels(closed, "pivot"); b = app.sr_levels(closed + [], "pivot")
check("pivot levels are deterministic on closed candles", a == b)
# evaluate_filters integration: default OFF unchanged, ON warn passes with warning, ON block blocks
import sqlite3
def setv(k, v):
    with app.db() as c: c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (k, str(v)))
for k in ("trend_filter", "chop_filter", "volume_filter", "supertrend_filter"): setv(k, "false")
setv("sr_filter", "false")
ok, note = app.evaluate_filters("X_USDT", "LONG", closed, 100.5, 100.0, 100.9)
check("S&R OFF: untouched", ok and note == "all filters passed", note)
setv("sr_near_atr", "0.2"); setv("sr_filter", "true"); setv("sr_source", "pivot")
ok, note = app.evaluate_filters("X_USDT", "LONG", closed, 100.5, 100.0, 100.9)
check("filter ON: BUY near resistance is NOT executed", (not ok) and "resistance" in note, note)
ok, note = app.evaluate_filters("X_USDT", "LONG", closed, 100.5, 100.0, 99.1)
check("filter ON: BUY near support is executed", ok and "support" in note, note)
ok, note = app.evaluate_filters("X_USDT", "SHORT", closed, 99.5, 100.0, 99.1)
check("filter ON: SELL near support is NOT executed", not ok, note)
ok, note = app.evaluate_filters("X_USDT", "SHORT", closed, 99.5, 100.0, 100.9)
check("filter ON: SELL near resistance is executed", ok, note)
setv("sr_filter", "false")
ok, note = app.evaluate_filters("X_USDT", "LONG", closed, 100.5, 100.0, 100.9)
check("filter OFF: BUY near resistance executes again", ok and note == "all filters passed", note)
code, payload = app.apply_settings({"sr_filter": True, "sr_source": "both", "sr_near_atr": 0.7})
check("apply_settings accepts S&R keys", code == 200 and payload["filters"]["sr_near_atr"] == 0.7, payload)
code, _ = app.apply_settings({"sr_source": "nope"})
check("apply_settings rejects bad sr_source", code == 400)
# swing levels
sw = [cd(i, 100, 101 + (5 if i == 10 else 0), 99 - (5 if i == 20 else 0), 100) for i in range(40)]
h, l = app.swing_levels(sw)
check("swing high / low found", 106 in h and 94 in l, (h, l))

# ---- breakout + retest (LONG) ----
def cdx(i,o,h,l,c): return {"time":1000+i*900,"open":o,"high":h,"low":l,"close":c,"vol":100.0}
rt=[cdx(i,99,100,98,99) for i in range(20)]
rt[20-6]=cdx(14,99,103,99,102.5)      # breakout: closes above level 101
for i in range(15,18): rt[i]=cdx(i,102.5,103,102,102.6)
rt[18]=cdx(18,102.6,102.8,101.1,102.2) # retest touches 101 and holds
rt[19]=cdx(19,102.2,103,102,102.8)
lv=[{"name":"R1","price":101.0,"type":"pivot"}]
r=app.breakout_retest(rt,"LONG",102.8,lv,2.0)
check("LONG breakout+retest detected", r and r["name"]=="R1", r)
check("no retest without breakout", app.breakout_retest(closed,"LONG",100.0,lv,2.0) is None)
mirror=[dict(c, high=200-c["low"], low=200-c["high"], open=200-c["open"], close=200-c["close"]) for c in rt]
r=app.breakout_retest(mirror,"SHORT",200-102.8,[{"name":"S1","price":99.0,"type":"pivot"}],2.0)
check("SHORT breakdown+retest detected", r and r["name"]=="S1", r)
print("\nFAILED" if fails else "\nALL PASSED"); sys.exit(1 if fails else 0)
