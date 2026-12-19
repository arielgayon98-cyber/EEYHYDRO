"""
Offline regression tests for the three fixes (no internet, no MEXC, paper trading only):

    python test_regressions.py

  1. scanner logging line (TypeError: %d format) never fails and never breaks the worker
  2. every timeframe can be saved, is read back, and the scanner downloads candles for THAT timeframe
  3. MEXC ticker failures give readable errors (no silent empty list), stale cache is only used by the dashboard
"""
import os; os.environ["LOCK_STRATEGY_TF"]="0"
import os, sys, tempfile, time, logging, re

TMP = tempfile.mkdtemp()
os.environ.update(DB_PATH=os.path.join(TMP, "reg.db"), DISABLE_BACKGROUND_BOT="true", SIGNAL_TIMEFRAME="Min15",
                  EMA_FAST="5", EMA_SLOW="10", BTC_FILTER="false", SUPERTREND_FILTER="false")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import requests  # noqa: E402
import app  # noqa: E402

FAILS = []
def check(name, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f"   -> {detail}"))
    if not cond:
        FAILS.append(name)

app.init_db()

# ------------------------------------------------------------------ 1. scanner logging
class Capture(logging.Handler):
    def __init__(self):
        super().__init__(); self.records, self.errors = [], []
    def emit(self, record):
        try:
            self.records.append(record.getMessage())          # raises TypeError on a bad format string
        except Exception as e:
            self.errors.append(repr(e))
    def handleError(self, record):
        self.errors.append("handleError")

cap = Capture()
app.log.addHandler(cap); app.log.setLevel(logging.INFO)
real_scan_once = app.scan_once
app.scan_once = lambda: ["BTC_USDT", "ETH_USDT"]
app.CURRENT_TF["label"] = "15m"
app.SCAN_STATE.update(fetched=3, cached=2, errors=1, skipped_symbols=0, rate_limited=True)
class Stop(Exception): pass
def _sleep(_s): raise Stop()
real_sleep, app.time.sleep = app.time.sleep, _sleep
try:
    app.worker()
except Stop:
    pass
finally:
    app.time.sleep = real_sleep
line = next((r for r in cap.records if r.startswith("Scanner updated")), "")
check("worker logs 'Scanner updated' line", bool(line), cap.records)
check("logging line has no format error", not cap.errors, cap.errors)
check("logging line shows the timeframe label first", "[15m]: 2 coins" in line, line)
check("logging line shows counters + rate-limit flag", "fetched 3, cached 2, errors 1, skipped 0 | RATE-LIMITED" in line, line)
check("a successful scan leaves last_error empty", app.SCAN_STATE.get("last_error") is None, app.SCAN_STATE.get("last_error"))
# even if the logger itself explodes, the scan result must stay "ok"
class Boom(logging.Handler):
    def emit(self, record): raise RuntimeError("log sink down")
    def handleError(self, record): raise RuntimeError("log sink down")
boom = Boom(); app.log.addHandler(boom)
app.SCAN_STATE["last_error"] = None
app.time.sleep = _sleep
try:
    app.worker()
except Stop:
    pass
finally:
    app.time.sleep = real_sleep; app.log.removeHandler(boom)
check("a broken log handler does not mark the scan as failed", app.SCAN_STATE.get("last_error") is None, app.SCAN_STATE.get("last_error"))

# ------------------------------------------------------------------ 2. timeframes
WANT = {"Min1": "1m", "Min3": "3m", "Min5": "5m", "Min15": "15m", "Min30": "30m", "Min60": "1h",
        "Hour4": "4h", "Day1": "1d", "Week1": "1w"}
TICK = [{"symbol": "BTC_USDT", "lastPrice": 100.0, "riseFallRate": 0.01, "amount24": 1e6}]
app.fetch_tickers = lambda max_age=4.0: list(TICK)
app.fetch_contracts = lambda: {}
asked = []
def fake_candles(sym, tf, count=0):
    asked.append(tf); return []
app.fetch_candles = fake_candles
app.scan_once = real_scan_once
app.apply_settings({"ema100_break": False})   # the 1m EMA100 break trigger pins the scan to 1m; these checks cover the free timeframe choice
app.apply_settings({"watchlist": ["BTC"], "scan_mode": "favorites"})
for key, label in WANT.items():
    code, resp = app.apply_settings({"timeframe": key})
    saved = app.get_config()[1]
    asked.clear(); app._candle_cache.clear(); app._bad_symbols.clear()
    app.scan_once()
    check(f"timeframe {label}: saved + read back + status label", code == 200 and saved == key and resp["tf_label"] == label, (code, saved, resp))
    check(f"timeframe {label}: scanner downloads {key} candles (not 15m)", asked == [key], asked)
    check(f"timeframe {label}: scanner logging label follows", app.CURRENT_TF["label"] == label, app.CURRENT_TF)
code, resp = app.apply_settings({"timeframe": "Min2"})
check("unsupported timeframe is rejected", code == 400, (code, resp))
check("status API lists every selectable timeframe", {k for k, _ in app.status()["settings"]["timeframes"]} >= set(WANT))
check("timeframe survives a restart (stored in the database)", app.get_config()[1] == "Week1")

# the dashboard HTML must always carry the selector
html = open(os.path.join(HERE, "index.html"), encoding="utf-8").read()
check("index.html: selector is built from the built-in list (no API needed)", "function initTfSelector" in html and "\ninitTfSelector();" in html)
check("index.html: all 9 required timeframes are in the built-in list",
      all(f"'{k}','{v}'" in html for k, v in WANT.items()))
check("index.html: timeframe click saves via /api/settings", "saveSettings({timeframe:b.dataset.wtf})" in html)

# root cause of "Connecting to MEXC..." + empty selector: $('tp-multiplier') did not exist, the boot script crashed
ids_in_html = set(re.findall(r'\bid="([^"]+)"', html))
used = set(re.findall(r"\$\('([A-Za-z0-9_-]+)'\)", html))
missing = sorted(used - ids_in_html)
check("index.html: every $('id') used by the script exists in the page (no boot crash)", not missing, missing)
check("index.html: TP Multiplier input exists", 'id="tp-multiplier"' in html)


# ------------------------------------------------------------------ S&R anti-wall: ONE filter timeframe (1m->5m, 5m->15m)
asked_tf = []
def wall_candles(sym, tf):
    asked_tf.append(tf); return [{"time": i * 60, "open": 100, "high": 101, "low": 99, "close": 100, "vol": 1} for i in range(20)]
app.fetch_confirmed_htf = wall_candles
app.sr_check = lambda *a: ("ok", "S&R ok")
real_room = app.sr_room
def room_for(tf_with_wall):
    def _r(candles, price, source):
        near = {"atr": 1.0, "resistance": {"price": 100.2, "atr": 0.2, "pct": .2, "name": "R"}, "support": {"price": 99.8, "atr": .2, "pct": .2, "name": "S"}, "levels": []}
        far = {"atr": 1.0, "resistance": {"price": 120, "atr": 20, "pct": 20, "name": "R"}, "support": {"price": 80, "atr": 20, "pct": 20, "name": "S"}, "levels": []}
        return near if asked_tf[-1] == tf_with_wall else far
    return _r
app.apply_settings({"sr_filter": True, "sr_near_atr": 0.3, "volume_filter": False, "chop_filter": False,
                    "trend_filter": False, "supertrend_filter": False})
for entry, flt in (("Min1", "Min5"), ("Min5", "Min15"), ("Min15", "Min30"), ("Min60", "Hour4")):
    app.CURRENT_TF.update(key=entry, label=app.SIGNAL_TFS[entry][1])
    # walls sit on every OTHER higher timeframe, but not on the one that belongs to this entry timeframe -> must pass
    app.sr_room = lambda c, p, src, _f=flt: ({"atr": 1.0, "resistance": {"price": 120, "atr": 20, "pct": 20, "name": "R"}, "support": {"price": 80, "atr": 20, "pct": 20, "name": "S"}, "levels": []}
                                             if asked_tf[-1] == _f else
                                             {"atr": 1.0, "resistance": {"price": 100.2, "atr": .2, "pct": .2, "name": "R"}, "support": {"price": 99.8, "atr": .2, "pct": .2, "name": "S"}, "levels": []})
    asked_tf.clear()
    ok_, note = app.evaluate_filters("BTC_USDT", "LONG", [{"vol": 1}], 101, 100, 100)
    check(f"anti-wall {app.SIGNAL_TFS[entry][1]} entry: checks ONLY {app.SIGNAL_TFS[flt][1]}", asked_tf == [flt], asked_tf)
    check(f"anti-wall {app.SIGNAL_TFS[entry][1]} entry: walls on other timeframes do NOT block", ok_, note)
    # a wall on the filter timeframe itself still blocks
    app.sr_room = room_for(flt)
    asked_tf.clear()
    ok_, note = app.evaluate_filters("BTC_USDT", "LONG", [{"vol": 1}], 101, 100, 100)
    check(f"anti-wall {app.SIGNAL_TFS[entry][1]} entry: resistance on {app.SIGNAL_TFS[flt][1]} still blocks LONG", (not ok_) and f"near {app.SIGNAL_TFS[flt][1]} resistance" in note, note)
    ok_, note = app.evaluate_filters("BTC_USDT", "SHORT", [{"vol": 1}], 99, 100, 100)
    check(f"anti-wall {app.SIGNAL_TFS[entry][1]} entry: support on {app.SIGNAL_TFS[flt][1]} still blocks SHORT", (not ok_) and f"near {app.SIGNAL_TFS[flt][1]} support" in note, note)
app.sr_room = real_room


# ------------------------------------------------------------------ Supertrend info next to S&R, win rate, bias
def trend_candles(kind, n=40):
    out = []
    for i in range(n):
        base = 100.0 if i < 20 else (100.0 + (i - 19) * 4 * (1 if kind == "up" else -1))
        out.append({"time": i * 900, "open": base, "high": base + 1, "low": base - 1, "close": base, "vol": 1.0})
    return out
check("test fixture: supertrend_direction sees UP / DOWN",
      app.supertrend_direction(trend_candles("up")) == "UP" and app.supertrend_direction(trend_candles("down")) == "DOWN")
app.CURRENT_TF.update(key="Min5", label="5m")
app.apply_settings({"sr_filter": True, "sr_near_atr": 0.3, "supertrend_filter": True, "volume_filter": False,
                    "chop_filter": False, "trend_filter": False})
WALL = {"atr": 1.0, "resistance": {"price": 100.2, "atr": .2, "pct": .2, "name": "R"}, "support": {"price": 99.8, "atr": .2, "pct": .2, "name": "S"}, "levels": []}
CLEAR = {"atr": 1.0, "resistance": {"price": 120, "atr": 20, "pct": 20, "name": "R"}, "support": {"price": 80, "atr": 20, "pct": 20, "name": "S"}, "levels": []}
def htf_for(kind):
    app.fetch_confirmed_htf = lambda sym, tf: trend_candles(kind)
app.sr_room = lambda c, p_, src: WALL
htf_for("down")
ok_, note = app.evaluate_filters("BTC_USDT", "LONG", [{"vol": 1}], 101, 100, 100)
check("S&R block + Supertrend block: BOTH reasons are shown", (not ok_) and "S&R anti-wall" in note and "supertrend: 15m" in note and "blocks LONG" in note, note)
htf_for("up")
ok_, note = app.evaluate_filters("BTC_USDT", "LONG", [{"vol": 1}], 101, 100, 100)
check("S&R block, Supertrend OK: note says Supertrend is not the blocker", (not ok_) and "S&R anti-wall" in note and "supertrend 15m UP OK (not blocking)" in note, note)
app.sr_room = lambda c, p_, src: CLEAR
htf_for("down")
ok_, note = app.evaluate_filters("BTC_USDT", "LONG", [{"vol": 1}], 101, 100, 100)
check("Supertrend alone blocks LONG: clear reason shown", (not ok_) and note.startswith("supertrend: 15m last closed candle is DOWN, blocks LONG"), note)
htf_for("up")
ok_, note = app.evaluate_filters("BTC_USDT", "LONG", [{"vol": 1}], 101, 100, 100)
check("all clear: entry allowed and note shows Supertrend OK", ok_ and "supertrend 15m UP OK" in note, note)
app.apply_settings({"supertrend_filter": False})
app.sr_room = lambda c, p_, src: WALL
ok_, note = app.evaluate_filters("BTC_USDT", "LONG", [{"vol": 1}], 101, 100, 100)
check("Supertrend filter OFF: no Supertrend text, S&R still blocks", (not ok_) and "supertrend" not in note.lower(), note)
app.sr_room = real_room

# win rate (round trip = open fee + close result)
with app.db() as c:
    for t in ("positions", "trades"): c.execute(f"DELETE FROM {t}")
    rows = [("A_USDT","LONG","OPEN",-1),("A_USDT","LONG","CLOSE",11),   # +10 net  win
            ("B_USDT","SHORT","OPEN",-1),("B_USDT","SHORT","CLOSE",-9), # -10 net  loss
            ("C_USDT","LONG","OPEN",-1),("C_USDT","LONG","CLOSE",1),    #  0 net   not a win
            ("D_USDT","SHORT","OPEN",-1),("D_USDT","SHORT","CLOSE",21), # +20 net  win
            ("E_USDT","LONG","OPEN",-1)]                                  # still open: not counted
    for sym, side, act, pnl in rows:
        c.execute("INSERT INTO trades(symbol,side,action,price,qty,pnl,reason,created_at) VALUES(?,?,?,?,?,?,?,?)", (sym, side, act, 1, 1, pnl, "t", "x"))
st_ = app.trade_stats()
check("win rate: 4 closed, 2 wins -> 50%", st_["trades"] == 4 and st_["wins"] == 2 and st_["losses"] == 2 and st_["win_rate"] == 50.0, st_)
check("win rate: LONG 1/2 and SHORT 1/2", st_["long"]["win_rate"] == 50.0 and st_["short"]["win_rate"] == 50.0 and st_["long"]["trades"] == 2, st_)
check("win rate: net and profit factor", st_["net"] == 20.0 and st_["profit_factor"] == 3.0, st_)
with app.db() as c:
    c.execute("DELETE FROM trades")
check("win rate: empty history -> None, no crash", app.trade_stats()["win_rate"] is None)
check("win rate is part of /api/status", "stats" in app.status())

# multi-timeframe bias
def fake_klines(kind_by_tf):
    def _f(symbol, interval=None, start=None, end=None, priority=False):
        sec = app.SIGNAL_TFS[interval][0]; k = kind_by_tf[interval]
        out = []
        for i in range(60):
            base = 100.0 if i < 30 else (100.0 + (i - 29) * 4 * (1 if k == "up" else -1))
            out.append({"time": int(time.time()) - (60 - i + 2) * sec, "open": base, "high": base + 1, "low": base - 1, "close": base, "vol": 1})
        return out
    return _f
real_normalize = app.normalize_klines
app.normalize_klines = lambda raw: raw
app.fetch_klines = fake_klines({tf: "up" for tf in app.BIAS_TFS})
b = app.compute_bias("BTC_USDT")
check("bias: all timeframes UP -> BULLISH", b["bias"] == "BULLISH" and b["up"] == 6 and len(b["timeframes"]) == 6, b)
app.fetch_klines = fake_klines({tf: "down" for tf in app.BIAS_TFS})
check("bias: all timeframes DOWN -> BEARISH", app.compute_bias("BTC_USDT")["bias"] == "BEARISH")
app.fetch_klines = fake_klines({"Min1": "up", "Min5": "up", "Min15": "up", "Min60": "down", "Hour4": "down", "Day1": "up"})
check("bias: 4 UP / 2 DOWN -> BULLISH (>= 2/3)", app.compute_bias("BTC_USDT")["bias"] == "BULLISH")
app.fetch_klines = fake_klines({"Min1": "up", "Min5": "down", "Min15": "up", "Min60": "down", "Hour4": "up", "Day1": "down"})
check("bias: 3 UP / 3 DOWN -> MIXED", app.compute_bias("BTC_USDT")["bias"] == "MIXED")
def boom_klines(*a, **k): raise requests.exceptions.ConnectionError("down")
app.fetch_klines = boom_klines
bb = app.compute_bias("BTC_USDT")
check("bias: MEXC down -> N/A, never a fake direction", bb["bias"] == "N/A" and all(x["direction"] == "N/A" for x in bb["timeframes"]), bb)
app.normalize_klines = real_normalize
# favorites bias: cached, shown in the favorites rows, refreshed one coin at a time through the rate gate
app._bias_cache.clear()
check("favorites bias: nothing cached -> None (UI shows 'bias ...')", app.cached_bias("BTC_USDT") is None)
app._bias_cache["BTC_USDT"] = (time.time() - 90, {"bias": "BULLISH", "up": 5, "down": 1})
cb = app.cached_bias("BTC_USDT")
check("favorites bias: cached value returned with its age", cb and cb["bias"] == "BULLISH" and 85 <= cb["age"] <= 95, cb)
app._bias_cache["OLD_USDT"] = (time.time() - 4000, {"bias": "BULLISH", "up": 5, "down": 1})
check("favorites bias: very old value is not shown", app.cached_bias("OLD_USDT") is None)
TICK.append({"symbol": "ETH_USDT", "lastPrice": 50.0, "riseFallRate": 0.0, "amount24": 1e6})
code_, _r = app.apply_settings({"watchlist": ["BTC", "ETH"], "scan_mode": "favorites"})
assert code_ == 200, _r
rows_ = app.status()["watchlist"]
check("favorites bias: /api/status watchlist rows carry bias", {r["symbol"]: r["bias"] for r in rows_}["BTC_USDT"]["bias"] == "BULLISH")
calls_ = []
def one_by_one(sym, priority=True):
    calls_.append((sym, priority)); return {"bias": "MIXED", "up": 3, "down": 3, "timeframes": []}
app.compute_bias = one_by_one
app._bias_cache.clear()
class Done(Exception): pass
_n = [0]
def _sl(sec):
    _n[0] += 1
    if _n[0] >= 3: raise Done()
app.time.sleep = _sl
try: app.bias_worker()
except Done: pass
finally: app.time.sleep = real_sleep
check("favorites bias worker: one coin per step, via the rate gate (priority=False)", calls_ == [("BTC_USDT", False), ("ETH_USDT", False)], calls_)
calls_.clear(); _n[0] = 0
app.time.sleep = _sl
try: app.bias_worker()
except Done: pass
finally: app.time.sleep = real_sleep
check("favorites bias worker: fresh cache -> no new MEXC requests", calls_ == [], calls_)
html2 = open(os.path.join(HERE, "index.html"), encoding="utf-8").read()
check("index.html: win rate card + bias card exist", 'id="wincard"' in html2 and 'id="biascard"' in html2 and "/api/bias?symbol=" in html2)

# ------------------------------------------------------------------ 3. MEXC market data
def fail_with(exc):
    def _g(path, params=None, timeout=12): raise exc
    return _g
def reset_ticker():
    A._ticker_cache.update(t=0.0, data=[])
    A._ticker_state.update(error=None, error_at=0.0, fails=0, ok_at=0.0, next_retry=0.0)

# the earlier sections replaced fetch_tickers with a fake, so load a pristine copy of app.py for the real one
import importlib.util
spec = importlib.util.spec_from_file_location("app_real", os.path.join(HERE, "app.py"))
app_real = importlib.util.module_from_spec(spec); spec.loader.exec_module(app_real)
A = app_real
A.log.setLevel(logging.CRITICAL)

class Resp:
    def __init__(self, code): self.status_code = code
def http_err(code):
    e = requests.exceptions.HTTPError(f"{code}"); e.response = Resp(code); return e

cases = [
    ("HTTP 403 (blocked IP / region)", http_err(403), "HTTP 403"),
    ("HTTP 429", A.RateLimited(429, "HTTP 429"), "rate limit"),
    ("HTTP 502", http_err(502), "server error"),
    ("timeout", requests.exceptions.ReadTimeout("t"), "timeout"),
    ("DNS / connection", requests.exceptions.ConnectionError("dns"), "Cannot reach contract.mexc.com"),
    ("non-JSON body", ValueError("Expecting value"), "not valid JSON"),
    ("MEXC code error", A.MexcError(602, "bad sign"), "rejected"),
]
for name, exc, needle in cases:
    reset_ticker(); A.get_json = fail_with(exc)
    st = A.status()
    err = st.get("market_error") if isinstance(st, dict) else None
    check(f"MEXC failure [{name}] -> readable market_error on the dashboard", bool(err) and needle in err, st if not err else err)
    check(f"MEXC failure [{name}] -> never an empty silent list", isinstance(st, dict) and st["top_gainers"] == [] and not st["market_status"]["ok"])
    check(f"MEXC failure [{name}] -> account data still returned", isinstance(st, dict) and "equity" in st and st.get("settings", {}).get("timeframes"))

reset_ticker(); A.get_json = lambda path, params=None, timeout=12: []
st = A.status()
check("empty ticker list is reported, not shown as 'no coins'", "empty ticker list" in (st.get("market_error") or ""), st.get("market_error"))
reset_ticker(); A.get_json = lambda path, params=None, timeout=12: [{"foo": 1}]
check("malformed ticker list is reported", "unexpected format" in (A.status().get("market_error") or ""))

# success path + Top Gainers
GOOD = [{"symbol": "AAA_USDT", "lastPrice": "1.5", "riseFallRate": "0.30", "amount24": "5000"},
        {"symbol": "BTC_USDT", "lastPrice": "100", "riseFallRate": "0.01", "amount24": "9000"},
        {"symbol": "BBB_USDT", "lastPrice": "2", "riseFallRate": "-0.10", "amount24": "10"}]
calls = []
def good(path, params=None, timeout=12): calls.append(path); return [dict(x) for x in GOOD]
reset_ticker(); A.get_json = good
st = A.status()
check("working MEXC -> Top Gainers sorted, no error", st["market_error"] is None and [r["symbol"] for r in st["top_gainers"]][0] == "AAA_USDT", st["top_gainers"])
check("working MEXC -> market_status ok", st["market_status"]["ok"] is True)
n = len(calls); A.status(); A.status()
check("ticker cache: repeated polls reuse one MEXC call", len(calls) == n, (n, len(calls)))
mk = A.api_markets()
check("/api/markets returns rows", isinstance(mk, dict) and mk["count"] == 3, mk)

# outage after a good fetch: dashboard shows cached prices WITH a warning; the scanner path never gets stale data
A.get_json = fail_with(requests.exceptions.ConnectionError("down"))
A._ticker_cache["t"] = time.time() - 20           # cache is old, MEXC now down
A._ticker_state["next_retry"] = 0.0
st = A.status()
check("outage: dashboard keeps cached prices and warns", st["top_gainers"] and "Showing cached prices" in (st["market_error"] or ""), st["market_error"])
try:
    A.fetch_tickers(max_age=0); stale_used = True
except A.MarketDataError as e:
    stale_used = False
check("outage: scanner (max_age=0) refuses stale prices", stale_used is False)
A._ticker_cache["t"] = time.time() - (A.TICKER_STALE_MAX + 60)
st = A.status()
check("outage longer than the stale limit: list empty + clear error", st["top_gainers"] == [] and st["market_error"], st["market_error"])
r = A.api_markets()
check("/api/markets outage -> HTTP 503 with a readable message", getattr(r, "status_code", 0) == 503 and b"Cannot reach" in r.body, getattr(r, "body", r))

# backoff: a polling dashboard must not hammer MEXC while it is down
reset_ticker(); calls.clear()
def count_fail(path, params=None, timeout=12): calls.append(path); raise requests.exceptions.ConnectionError("down")
A.get_json = count_fail
for _ in range(6): A.status()
check("outage: dashboard polls do not hammer MEXC (backoff)", len(calls) == 1, len(calls))
# recovery
A.get_json = good; A._ticker_state["next_retry"] = 0.0
st = A.status()
check("recovery: error clears when MEXC is back", st["market_error"] is None and st["top_gainers"], st["market_error"])
# scanner keeps its own error path: worker records the readable message
reset_ticker(); A.get_json = fail_with(http_err(403))
try:
    A.scan_once(); msg = ""
except Exception as e:
    msg = str(e)
check("scanner: MEXC failure surfaces a readable last_error message", "HTTP 403" in msg, msg)

# no live-order code was introduced
code = open(os.path.join(HERE, "app.py"), encoding="utf-8").read()
check("paper only: no order / private MEXC endpoint is called", not re.search(r"/api/v1/private|order/submit|X-MEXC-APIKEY|ApiKey", code, re.I))

print(f"\n{'ALL PASSED' if not FAILS else str(len(FAILS)) + ' FAILED: ' + ', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
