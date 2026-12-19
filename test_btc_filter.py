"""
Offline test of the BTC MARKET DIRECTION FILTER together with the 3m EMA 2/6 entry and the 5m Supertrend filter.
No internet, no MEXC, paper trading only:   python test_btc_filter.py

Covers: first-start defaults, BUY / SELL allowed, BUY / SELL blocked by BTC, BTC NEUTRAL, missing / stale BTC data (fail-safe),
filter OFF, Supertrend mismatch, both filters together, reversal, TP / SL still working, no duplicate entries,
confirmed-candle-only BTC data, ONE shared BTC request for many coins, settings validation and the dashboard payload.
"""
import os; os.environ["LOCK_STRATEGY_TF"]="0"; os.environ["MAX_SAME_SIDE"]="0"; os.environ["SL_MODE"]="pct"
import os, sys, tempfile, time

TMP = tempfile.mkdtemp()
# NOTE: SIGNAL_TIMEFRAME / EMA_* / BTC_FILTER / SUPERTREND_FILTER are deliberately NOT set: the defaults are part of the test.
os.environ.update(DB_PATH=os.path.join(TMP, "btc.db"), PAPER_START_BALANCE="1000", LEVERAGE="20", MARGIN_PER_TRADE="50",
                  MAX_OPEN_POSITIONS="10", STOP_LOSS_PCT="2", TAKER_FEE_RATE="0.0004", DISABLE_BACKGROUND_BOT="true")
for k in ("SIGNAL_TIMEFRAME", "EMA_FAST", "EMA_SLOW", "BTC_FILTER", "BTC_FILTER_TIMEFRAME", "SUPERTREND_FILTER"):
    os.environ.pop(k, None)
HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (HERE, os.path.dirname(HERE)):
    sys.path.insert(0, _p)
import app  # noqa: E402
app.SYNC_ENTRY_3M = False   # this legacy scan test expects the old immediate entry on the closed 1m cross; sync is covered in test_sync_entry.py

FAILS = []
def check(name, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f"   -> {detail}"))
    if not cond:
        FAILS.append(name)

# ------------------------------------------------------------------ fake market
NOW = time.time()
S3, S5, S15 = 180, 300, 900
LAST3 = int((NOW - app.CANDLE_SETTLE_SECONDS) // S3) * S3 - S3                 # start of the last CLOSED 3m candle
LAST15 = int((NOW - app.CANDLE_SETTLE_SECONDS) // S15) * S15 - S15             # start of the last CLOSED 15m candle
TICKERS, CANDLES3, CONTRACTS = [], {}, {}
KL = {}                      # (symbol, interval) -> raw candle list served by the fake fetch_klines
KL_CALLS = []                # (symbol, interval) of every candle request
KL_FAIL = {"btc": False}

def cross_candles(kind, n=40, base=100.0):
    """3m candles whose LAST CLOSED candle makes EMA2 cross EMA6 (up = BUY / LONG, down = SELL / SHORT)."""
    sign = 1 if kind == "up" else -1
    closes = [base - sign * 0.4 * i for i in range(n - 1)]
    closes.append(closes[-1] + sign * 8.0)
    out = [{"time": LAST3 - (n - 1 - i) * S3, "open": c, "high": c + 0.3, "low": c - 0.3, "close": c, "vol": 100.0, "amount": 1.0}
           for i, c in enumerate(closes)]
    out.append({"time": LAST3 + S3, "open": closes[-1], "high": closes[-1], "low": closes[-1], "close": closes[-1], "vol": 5.0, "amount": 1.0})
    return out

def trend(kind, sec, end_start, n=80, base=100.0, step=0.8, rng=0.3):
    """n candles ending at `end_start` (their start time). up / down trend."""
    sign = 1 if kind == "up" else -1
    return [{"time": end_start - (n - 1 - i) * sec, "open": base + sign * step * i, "high": base + sign * step * i + rng,
             "low": base + sign * step * i - rng, "close": base + sign * step * i, "vol": 1.0, "amount": 1.0} for i in range(n)]

def btc15(kind):
    """BTC 15m candles: last CLOSED candle + a still-forming candle with the OPPOSITE move (must never be used)."""
    if kind == "neutral":                      # long rise, then a pullback: Supertrend DOWN but EMA9 > EMA21
        closes = [60000 + 60 * i for i in range(70)]
        for _ in range(10):
            closes.append(closes[-1] - 25)
    else:
        sign = 1 if kind == "up" else -1
        closes = [60000 + sign * 40 * i for i in range(80)]
    out = [{"time": LAST15 - (len(closes) - 1 - i) * S15, "open": c, "high": c + 15, "low": c - 15, "close": c, "vol": 1.0, "amount": 1.0}
           for i, c in enumerate(closes)]
    crash = closes[-1] - (5000 if kind != "down" else -5000)
    out.append({"time": LAST15 + S15, "open": crash, "high": crash + 15, "low": crash - 15, "close": crash, "vol": 1.0, "amount": 1.0})
    return out

def sig_price(kind, base=100.0):
    """Price the bot uses for a cross (= close of the last closed 3m candle); the live Supertrend replaces its ACTIVE candle with it."""
    return cross_candles(kind, base=base)[-2]["close"]

def st5(kind, price):
    """5m candles incl. the currently ACTIVE 5m candle (the live Supertrend filter needs it); the trend ENDS at `price`."""
    active = int(time.time()) - int(time.time()) % S5
    sign = 1 if kind == "up" else -1
    return trend(kind, S5, active, n=80, base=price - sign * 0.8 * 79, step=0.8, rng=0.3)

def flat_candles(n=40):
    return [{"time": LAST3 - (n - 1 - i) * S3 + (S3 if i == n else 0), "open": 100.0, "high": 100.1, "low": 99.9, "close": 100.0, "vol": 100.0, "amount": 1.0}
            for i in range(n)] + [{"time": LAST3 + S3, "open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "vol": 1.0, "amount": 1.0}]

def fake_klines(symbol, interval=None, start=None, end=None, priority=False):
    KL_CALLS.append((symbol, interval))
    if symbol == app.BTC_SYMBOL and KL_FAIL["btc"]:
        raise app.MexcError(-1, "BTC feed down")
    data = KL.get((symbol, interval))
    if data is None:
        raise app.MexcError(600, f"no fake data for {symbol} {interval}")
    return [dict(x) for x in data]

app.fetch_klines = fake_klines
app.fetch_tickers = lambda max_age=4.0: list(TICKERS)
app.fetch_contracts = lambda: CONTRACTS
app.fetch_candles = lambda sym, tf, count=0: CANDLES3.get(sym) or flat_candles()

def setup(symbols, price=100.0):
    TICKERS[:] = [{"symbol": s, "lastPrice": price, "riseFallRate": 0.01, "amount24": 1e6} for s in symbols]

def set_btc(kind):
    KL[(app.BTC_SYMBOL, "Min15")] = btc15(kind)
    KL_FAIL["btc"] = False
    app.BTC_STATE.update(key=None, bias="UNAVAILABLE", candle=None, valid_until=0.0, attempt_at=0.0, error="reset")

def set_st(sym, kind, signal=None, base=100.0):
    """5m Supertrend direction `kind` for `sym`; `signal` = the cross ('up' BUY / 'down' SELL) that will be evaluated against it."""
    KL[(sym, "Min5")] = st5(kind, sig_price(signal or kind, base))

def reset_db():
    with app.db() as c:
        for t in ("positions", "trades", "signals"):
            c.execute(f"DELETE FROM {t}")
        c.execute("UPDATE account SET balance=1000, realized_pnl=0 WHERE id=1")
    app._candle_cache.clear(); app._bad_symbols.clear()
    app.LAST_DECISION.update(symbol=None, allowed=None, code=None, reason="")
    KL_CALLS.clear()

def positions():
    return {p["symbol"]: p for p in app.get_positions()}

def sig_rows():
    with app.db() as c:
        return [dict(r) for r in c.execute("SELECT symbol, signal, status, note FROM signals ORDER BY id").fetchall()]

def trade_rows(action=None):
    with app.db() as c:
        q = "SELECT symbol, side, action, price, reason FROM trades" + (" WHERE action=?" if action else "") + " ORDER BY id"
        return [dict(r) for r in (c.execute(q, (action,)) if action else c.execute(q)).fetchall()]

def invariant(label):
    a, pos = app.get_account(), app.get_positions()
    check(f"accounting invariant {label}", abs(a["balance"] + sum(p["margin"] for p in pos) - (1000 + a["realized_pnl"])) < 1e-6, a)

# ------------------------------------------------------------------ 0. first-start defaults
app.init_db()
st = app.get_strategy(); wl, tf = app.get_config(); fs = app.get_filter_settings()
check("default entry timeframe is 3m", tf == "Min3", tf)
check("default EMA is 2 / 6", (st["fast"], st["slow"]) == (2, 6), st)
check("default Supertrend filter ON, ATR 10, factor 3.0", fs["supertrend_filter"] is True and fs["supertrend_atr_period"] == 10 and fs["supertrend_multiplier"] == 3.0, fs)
app.CURRENT_TF["key"] = "Min3"
check("default Supertrend timeframe for the 3m entry is 5m", app.configured_supertrend_tf(fs) == "Min5", app.configured_supertrend_tf(fs))
check("default BTC filter ON, timeframe 15m", fs["btc_filter"] is True and fs["btc_timeframe"] == "Min15", fs)

# ------------------------------------------------------------------ 1. BTC direction logic (confirmed candles)
def mk(closes, rng=15):
    return [{"time": i * 900, "open": c, "high": c + rng, "low": c - rng, "close": c, "vol": 1, "amount": 1} for i, c in enumerate(closes)]
check("btc_direction: rising BTC = BULLISH", app.btc_direction(mk([60000 + 40 * i for i in range(80)]))[0] == "BULLISH")
check("btc_direction: falling BTC = BEARISH", app.btc_direction(mk([60000 - 40 * i for i in range(80)]))[0] == "BEARISH")
nb = [60000 + 60 * i for i in range(70)]
for _ in range(10): nb.append(nb[-1] - 25)
check("btc_direction: Supertrend and EMA disagree = NEUTRAL", app.btc_direction(mk(nb))[0] == "NEUTRAL")
check("btc_direction: too few candles = UNAVAILABLE", app.btc_direction(mk([60000 + i for i in range(20)]))[0] == "UNAVAILABLE")

# ------------------------------------------------------------------ 2. settings + validation
app.apply_settings({"watchlist": ["BTC", "ETH", "SOL"], "scan_mode": "favorites"})
setup(["BTC_USDT", "ETH_USDT", "SOL_USDT"])
ok, r = app.apply_settings({"btc_timeframe": "Week1"})
check("BTC timeframe: unsupported value rejected", ok == 400, r)
ok, r = app.apply_settings({"btc_filter": "yes"})
check("BTC filter: non-boolean rejected", ok == 400, r)
ok, r = app.apply_settings({"btc_timeframe": "Min5", "btc_filter": True})
check("BTC timeframe / switch are configurable", ok == 200 and r["filters"]["btc_timeframe"] == "Min5" and r["filters"]["btc_filter"] is True, r)
ok, r = app.apply_settings({"btc_timeframe": "Min15"})
check("BTC timeframe back to 15m", ok == 200 and app.get_filter_settings()["btc_timeframe"] == "Min15", r)
ok, r = app.apply_settings({"timeframe": "Min3", "ema_fast": 2, "ema_slow": 6, "supertrend_filter": True, "supertrend_timeframe": "Min5",
                            "supertrend_atr_period": 10, "supertrend_multiplier": 3.0, "trend_filter": False, "chop_filter": False,
                            "volume_filter": False, "sr_filter": False})
check("full 3m / EMA 2-6 / ST 5m / BTC 15m setup accepted", ok == 200, r)

def run_scan(**syms):
    """syms: SYMBOL_USDT=kind ('up' = BUY cross, 'down' = SELL cross)."""
    CANDLES3.clear()
    for s_, kind in syms.items():
        CANDLES3[s_] = cross_candles(kind)
    app._candle_cache.clear()
    app.scan_once()

# ------------------------------------------------------------------ 3. BUY / SELL allowed
reset_db(); set_btc("up"); set_st("ETH_USDT", "up")
run_scan(ETH_USDT="up")
p = positions()
check("BUY: EMA cross + ST UP + BTC BULLISH -> LONG opened", p.get("ETH_USDT", {}).get("side") == "LONG", (p, sig_rows()))
check("BUY allowed: signal logged TAKEN with BTC note", sig_rows()[0]["status"] == "TAKEN" and "BTC 15m BULLISH OK" in (sig_rows()[0]["note"] or ""), sig_rows())
check("dashboard decision = ALLOWED", app.LAST_DECISION["allowed"] is True and app.LAST_DECISION["signal"] == "BUY" and app.LAST_DECISION["btc_bias"] == "BULLISH", app.LAST_DECISION)

reset_db(); set_btc("down"); set_st("ETH_USDT", "down")
run_scan(ETH_USDT="down")
p = positions()
check("SELL: EMA cross + ST DOWN + BTC BEARISH -> SHORT opened", p.get("ETH_USDT", {}).get("side") == "SHORT", (p, sig_rows()))

# ------------------------------------------------------------------ 4. blocked by BTC
reset_db(); set_btc("down"); set_st("ETH_USDT", "up")
run_scan(ETH_USDT="up")
rows = sig_rows()
check("BUY + BTC BEARISH -> BLOCKED (no position)", positions() == {} and rows[0]["status"] == "SKIPPED", (positions(), rows))
check("block reason says BTC Direction Mismatch", "BTC Direction Mismatch" in rows[0]["note"], rows)
check("dashboard: BLOCKED + BTC_MISMATCH", app.LAST_DECISION["allowed"] is False and app.LAST_DECISION["code"] == "BTC_MISMATCH", app.LAST_DECISION)
check("blocked BTC entry writes no OPEN trade", trade_rows("OPEN") == [], trade_rows())

reset_db(); set_btc("up"); set_st("ETH_USDT", "down")
run_scan(ETH_USDT="down")
check("SELL + BTC BULLISH -> BLOCKED", positions() == {} and "BTC Direction Mismatch" in sig_rows()[0]["note"], (positions(), sig_rows()))

reset_db(); set_btc("neutral"); set_st("ETH_USDT", "up"); set_st("SOL_USDT", "down")
run_scan(ETH_USDT="up", SOL_USDT="down")
check("BTC NEUTRAL blocks BUY and SELL", positions() == {} and all(r["status"] == "SKIPPED" for r in sig_rows()) and len(sig_rows()) == 2, sig_rows())
check("BTC NEUTRAL: reason names NEUTRAL", all("NEUTRAL" in r["note"] for r in sig_rows()), sig_rows())
check("BTC NEUTRAL: dashboard allows NONE", app.market_filter_payload()["btc_allows"] == "NONE" and app.market_filter_payload()["btc_bias"] == "NEUTRAL")

# ------------------------------------------------------------------ 5. BTC data missing / stale / only confirmed candles
reset_db(); set_btc("up"); set_st("ETH_USDT", "up")
KL_FAIL["btc"] = True
run_scan(ETH_USDT="up")
check("BTC data missing (MEXC error) -> entry BLOCKED (fail-safe)", positions() == {} and "BTC Data Unavailable" in sig_rows()[0]["note"], (positions(), sig_rows()))
check("BTC unavailable: dashboard code BTC_UNAVAILABLE", app.LAST_DECISION["code"] == "BTC_UNAVAILABLE" and app.market_filter_payload()["btc_bias"] == "UNAVAILABLE", app.LAST_DECISION)

reset_db(); set_btc("up"); set_st("ETH_USDT", "up")
KL[(app.BTC_SYMBOL, "Min15")] = btc15("up")[:30]                     # only 30 candles of BTC history
run_scan(ETH_USDT="up")
check("too little BTC history -> BLOCKED", positions() == {} and "BTC Data Unavailable" in sig_rows()[0]["note"], sig_rows())

reset_db(); set_btc("up"); set_st("ETH_USDT", "up")
app.refresh_btc_state()
check("BTC state is BULLISH before it goes stale", app.btc_snapshot()["bias"] == "BULLISH", app.btc_snapshot())
app.BTC_STATE["valid_until"] = time.time() - 1                        # the data is now too old...
app.BTC_STATE["candle"] = LAST15                                      # ...and no new candle can be downloaded
KL_FAIL["btc"] = True; app.BTC_STATE["attempt_at"] = 0.0
app.BTC_STATE["candle"] = LAST15 - 5 * S15
run_scan(ETH_USDT="up")
check("stale BTC data (refresh fails) -> BLOCKED", positions() == {} and "BTC Data Unavailable" in sig_rows()[0]["note"], sig_rows())

reset_db(); set_btc("up"); set_st("ETH_USDT", "up")
app.refresh_btc_state()
check("BTC uses ONLY confirmed candles (forming crash candle ignored)", app.btc_snapshot()["bias"] == "BULLISH" and app.BTC_STATE["candle"] == LAST15, (app.btc_snapshot(), LAST15))

# ------------------------------------------------------------------ 6. one shared BTC request for many coins
reset_db(); set_btc("up")
many = [f"C{i}_USDT" for i in range(8)]
setup(many); app.apply_settings({"watchlist": [m.replace("_USDT", "") for m in many]})
for m in many:
    set_st(m, "up")
run_scan(**{m: "up" for m in many})
btc_calls = [c for c in KL_CALLS if c[0] == app.BTC_SYMBOL]
check("8 coins signal at once -> 8 BUY entries", len(positions()) == 8, (len(positions()), sig_rows()))
check("BTC candles downloaded ONCE for all coins (shared)", len(btc_calls) == 1, btc_calls)
KL_CALLS.clear(); app.scan_once(); app.scan_once()
check("next scans reuse the cached BTC candles (0 requests)", [c for c in KL_CALLS if c[0] == app.BTC_SYMBOL] == [], KL_CALLS)
KL_CALLS.clear()
app.BTC_STATE["candle"] -= S15; app.BTC_STATE["attempt_at"] = 0.0         # a new BTC candle can now exist
app.refresh_btc_state(); app.refresh_btc_state()
check("a new BTC candle triggers exactly one request", len([c for c in KL_CALLS if c[0] == app.BTC_SYMBOL]) == 1, KL_CALLS)

# ------------------------------------------------------------------ 7. filter OFF / Supertrend interplay
setup(["BTC_USDT", "ETH_USDT", "SOL_USDT"]); app.apply_settings({"watchlist": ["BTC", "ETH", "SOL"]})
app.apply_settings({"btc_filter": False})
reset_db(); set_btc("down"); set_st("ETH_USDT", "up")
run_scan(ETH_USDT="up")
check("BTC filter OFF: BUY allowed even with BTC BEARISH", positions().get("ETH_USDT", {}).get("side") == "LONG", sig_rows())
check("BTC filter OFF: no BTC request at all", [c for c in KL_CALLS if c[0] == app.BTC_SYMBOL] == [], KL_CALLS)
check("BTC filter OFF: dashboard shows OFF", app.market_filter_payload()["btc_bias"] == "OFF")
app.apply_settings({"btc_filter": True})

reset_db(); set_btc("up"); set_st("ETH_USDT", "down", signal="up")
run_scan(ETH_USDT="up")
check("BUY + BTC BULLISH but 5m Supertrend DOWN -> BLOCKED", positions() == {} and "supertrend" in sig_rows()[0]["note"].lower(), sig_rows())
check("dashboard: Supertrend Mismatch", app.LAST_DECISION["code"] == "SUPERTREND_MISMATCH" and app.market_filter_payload()["decision"]["block_label"] == "Supertrend Mismatch", app.LAST_DECISION)

reset_db(); set_btc("down"); set_st("ETH_USDT", "down", signal="up")
run_scan(ETH_USDT="up")
check("both filters disagree -> BTC reason reported first", "BTC Direction Mismatch" in sig_rows()[0]["note"] and positions() == {}, sig_rows())

app.apply_settings({"supertrend_filter": False})
reset_db(); set_btc("up"); set_st("ETH_USDT", "down", signal="up")
run_scan(ETH_USDT="up")
check("Supertrend OFF: BUY allowed when BTC agrees", positions().get("ETH_USDT", {}).get("side") == "LONG", sig_rows())
app.apply_settings({"supertrend_filter": True})

# ------------------------------------------------------------------ 8. reversal
app.apply_settings({"exit_mode": "reverse"})
reset_db(); set_btc("up"); set_st("ETH_USDT", "up")
run_scan(ETH_USDT="up")
check("reversal setup: LONG open", positions().get("ETH_USDT", {}).get("side") == "LONG")
# opposite (SELL) cross while BTC is still BULLISH: the LONG must close, the SHORT must NOT open
set_st("ETH_USDT", "up", signal="down", base=101.0); app.BTC_STATE["attempt_at"] = 0.0   # ST still UP: the CROSS (not a live ST flip) closes the LONG
CANDLES3["ETH_USDT"] = cross_candles("down", base=101.0)
TICKERS[1]["lastPrice"] = sig_price("down", 101.0)                   # live price = cross price, so the live-ST exit does not interfere
app._candle_cache.clear(); app.scan_once()
TICKERS[1]["lastPrice"] = 100.0
rows = sig_rows()
check("SELL cross, BTC BULLISH: old LONG closed first", positions() == {} and len(trade_rows("CLOSE")) == 1, (positions(), trade_rows()))
check("SELL cross, BTC BULLISH: reverse SHORT is BLOCKED", rows[-1]["status"] == "SKIPPED" and "closed opposite position" in rows[-1]["note"] and "BTC Direction Mismatch" in rows[-1]["note"], rows)
invariant("after blocked reversal")

reset_db(); set_btc("up"); set_st("ETH_USDT", "up")
run_scan(ETH_USDT="up")
set_btc("down"); set_st("ETH_USDT", "down", base=101.0)                         # BTC turned bearish -> reversal is allowed
CANDLES3["ETH_USDT"] = cross_candles("down", base=101.0)
app._candle_cache.clear(); app.scan_once()
p = positions()
check("SELL cross, BTC BEARISH + ST DOWN: LONG closed and reversed to SHORT", p.get("ETH_USDT", {}).get("side") == "SHORT" and len(trade_rows("CLOSE")) == 1, (p, trade_rows()))
check("exactly ONE position per symbol after reversal", len([x for x in app.get_positions() if x["symbol"] == "ETH_USDT"]) == 1)
invariant("after reversal")

# ------------------------------------------------------------------ 9. no duplicate entries / entry lock
reset_db(); set_btc("up"); set_st("ETH_USDT", "up")
run_scan(ETH_USDT="up"); app.scan_once(); app._candle_cache.clear(); app.scan_once()
check("same candle never opens twice", len(trade_rows("OPEN")) == 1 and len(positions()) == 1, trade_rows())
# a second BUY cross on the NEXT candle while LONG is open is ignored (same-side)
app.process_signal("ETH_USDT", "LONG", LAST3 + 99, 1, 0, 1, 100.0, True, "")
check("second BUY while LONG is open is IGNORED (no duplicate)", len(trade_rows("OPEN")) == 1 and sig_rows()[-1]["status"] == "IGNORED", sig_rows())
app._candle_cache.clear()
cl2 = CANDLES3["ETH_USDT"][:-1]; cl2 = cl2[:-1] + [dict(cl2[-1], time=LAST3 + 12345)]
app.handle_signal("ETH_USDT", "LONG", cl2, 1.0, 0.5)
check("same-side signal never reaches the BTC gate (decision = POSITION_ACTIVE)", app.LAST_DECISION["code"] == "POSITION_ACTIVE" and len(trade_rows("OPEN")) == 1, app.LAST_DECISION)

# ------------------------------------------------------------------ 10. SL / TP still work with the filters
reset_db(); set_btc("up"); set_st("ETH_USDT", "up")
run_scan(ETH_USDT="up")
entry = positions()["ETH_USDT"]["entry"]
TICKERS[1]["lastPrice"] = entry * 0.97
app.scan_once()
cl = trade_rows("CLOSE")
check("stop loss still closes the position (BTC bullish does not hold it)", positions() == {} and cl and "STOP LOSS" in cl[0]["reason"], (positions(), cl))
invariant("after SL")
TICKERS[1]["lastPrice"] = 100.0

app.apply_settings({"exit_mode": "both", "tp_multiplier": 1.0})
reset_db(); set_btc("up"); set_st("ETH_USDT", "up")
run_scan(ETH_USDT="up")
pos = positions().get("ETH_USDT")
check("TP mode: entry opened with a saved TP target", pos is not None and pos.get("tp_price"), pos)
if pos and pos.get("tp_price"):
    TICKERS[1]["lastPrice"] = pos["tp_price"] + 0.5
    app.scan_once()
    cl = trade_rows("CLOSE")
    check("take profit still closes at the target", positions() == {} and cl and "TAKE PROFIT" in cl[0]["reason"], (positions(), cl))
    invariant("after TP")
TICKERS[1]["lastPrice"] = 100.0
app.apply_settings({"exit_mode": "reverse"})

# ------------------------------------------------------------------ 11. BTC itself + timeframe change
reset_db(); set_btc("down"); set_st("BTC_USDT", "up")
run_scan(BTC_USDT="up")
check("the BTC pair itself is gated too (BUY + BTC BEARISH blocked)", positions() == {} and "BTC Direction Mismatch" in sig_rows()[0]["note"], sig_rows())

reset_db(); set_btc("up")
app.apply_settings({"btc_timeframe": "Min5"})
KL[(app.BTC_SYMBOL, "Min5")] = trend("down", S5, int((time.time() - app.CANDLE_SETTLE_SECONDS) // S5) * S5 - S5, n=80, base=60000, step=40, rng=15)
app.refresh_btc_state(); snap = app.btc_snapshot()
check("changing the BTC timeframe re-reads BTC on that timeframe (never reuses the 15m result)", snap["bias"] == "BEARISH" and app.BTC_STATE["key"][0] == "Min5", snap)
app.apply_settings({"btc_timeframe": "Min15"})

# ------------------------------------------------------------------ 12. dashboard payload
setup(["BTC_USDT", "ETH_USDT", "SOL_USDT"])
reset_db(); set_btc("up"); set_st("ETH_USDT", "up")
run_scan(ETH_USDT="up")
sj = app.status()
sj = sj if isinstance(sj, dict) else {}
mf = sj.get("market_filter", {})
need = {"btc_bias", "btc_timeframe", "btc_label", "btc_allows", "supertrend_status", "supertrend_timeframe", "ema_fast", "ema_slow", "decision"}
check("status API exposes the market_filter block", need <= set(mf), sorted(need - set(mf)))
check("status: BTC BULLISH / 15m / allows BUY", mf.get("btc_bias") == "BULLISH" and mf.get("btc_label") == "15m" and mf.get("btc_allows") == "BUY", mf)
check("status: Supertrend 5m UP, EMA 2/6, decision ALLOWED", mf.get("supertrend_status") == "UP" and mf.get("supertrend_timeframe") == "5m" and (mf.get("ema_fast"), mf.get("ema_slow")) == (2, 6) and mf["decision"]["allowed"] is True, mf)
check("status: settings carry btc_filter / btc_timeframe", sj.get("settings", {}).get("filters", {}).get("btc_timeframe") == "Min15", sj.get("settings", {}).get("filters"))

print()
print("ALL BTC FILTER TESTS PASSED" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")
sys.exit(1 if FAILS else 0)
