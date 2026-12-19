"""
Offline self-test of the PAPER order execution engine (no internet, no MEXC, no real orders).

    python test_execution.py          (ONE command: execution engine + entry filters + exit modes + leverage + manual orders)

It uses a throw-away database and fake MEXC data, and checks:
  * LONG / SHORT entry on a confirmed EMA 5/10 cross (price = closed candle close, margin, fee, balance)
  * the same cross is never executed twice
  * the opposite cross closes the old side and reverses (take profit)
  * stop loss, simulated liquidation (loss capped at margin), position cap, never-negative balance
  * the still-forming candle is never used for a signal
  * accounting invariant after every step: balance + used margin == start balance + realized PnL
  * FAVORITE MODE scans only favorites, SYSTEM SCANNER MODE scans every contract (incl. a brand-new listing)
  * MEXC errors (rate limit / code 600) never crash the scan
  * ENTRY FILTERS (ex test_filters.py): ON/OFF settings, Volume (> avg x mult), Chop (EMA gap + ADX), Trend (1h EMA50),
    SKIPPED logging with the reason, and an opposite cross still CLOSES a position when the filter blocks the re-entry
  * EXIT MODES: reverse / tp / "both" (close at the TP target OR at the opposite cross, whichever comes first)
  * LEVERAGE 1x-125x saved in the database (bot + manual entries, liquidation at the position's own leverage)
  * TRAILING STOP: arming, ratcheting peak, close level, LONG/SHORT, off, TP priority, old databases
  * MULTI-TIMEFRAME SUPERTREND: fixed mappings, confirmed HTF close only, BUY/SELL validation, configurable ATR/multiplier
  * MANUAL ORDERS: place_order (Buy/Sell market) and close_position (quick close), validation and accounting
"""
import os; os.environ["LOCK_STRATEGY_TF"]="0"; os.environ["MAX_SAME_SIDE"]="0"; os.environ["SL_MODE"]="pct"
import os, sys, tempfile, time

TMP = tempfile.mkdtemp()
os.environ.update(DB_PATH=os.path.join(TMP, "test.db"), PAPER_START_BALANCE="1000", LEVERAGE="20",
                  MARGIN_PER_TRADE="50", MAX_OPEN_POSITIONS="5", STOP_LOSS_PCT="2", TAKER_FEE_RATE="0.0004",
                  SIGNAL_TIMEFRAME="Min15", DISABLE_BACKGROUND_BOT="true",
                  # these suites test the older EMA 5/10 behaviour; the new defaults (3m, EMA 2/6, ST + BTC filter ON) are tested in test_btc_filter.py
                  EMA_FAST="5", EMA_SLOW="10", BTC_FILTER="false", SUPERTREND_FILTER="false")
HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (HERE, os.path.dirname(HERE)):      # works from the project folder and from tests/
    sys.path.insert(0, _p)
import app  # noqa: E402

FAILS = []
def check(name, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f"   -> {detail}"))
    if not cond:
        FAILS.append(name)

SEC = 900
NOW = time.time()
LAST = int((NOW - app.CANDLE_SETTLE_SECONDS) // SEC) * SEC - SEC      # start of the last CLOSED 15m candle
TICKERS, CANDLES, CONTRACTS = [], {}, {}

def candles(kind, n=40, forming_only=False, base=100.0):
    """kind 'up': falling market, then the LAST closed candle jumps -> EMA5 crosses above EMA10 exactly there.
       kind 'down': the mirror image -> EMA5 crosses below EMA10 on the last closed candle."""
    sign = 1 if kind == "up" else -1
    closes = [base - sign * 0.4 * i for i in range(n - 1)]
    closes.append(closes[-1] + sign * 8.0)
    out = []
    for i, c in enumerate(closes):
        t = LAST - (n - 1 - i) * SEC
        out.append({"time": t, "open": c, "high": c + 0.3, "low": c - 0.3, "close": c, "vol": 100.0, "amount": 1.0})
    if forming_only:                      # drop the real cross candle, put the cross into the still-forming candle
        out = out[:-1]
        out.append({"time": LAST, "open": out[-1]["close"], "high": 1, "low": 1, "close": out[-1]["close"], "vol": 1, "amount": 1})
    out.append({"time": LAST + SEC, "open": closes[-1], "high": closes[-1], "low": closes[-1], "close": closes[-1],
                "vol": 5.0, "amount": 1.0})               # forming candle (must never be used)
    return out

def setup(symbols, price=100.0):
    TICKERS[:] = [{"symbol": s, "lastPrice": price, "riseFallRate": 0.01, "amount24": 1e6} for s in symbols]
app.fetch_tickers = lambda max_age=4.0: list(TICKERS)
app.fetch_candles = lambda sym, tf, count=0: CANDLES[sym]
app.fetch_contracts = lambda: CONTRACTS

def reset_db(balance=1000.0):
    with app.db() as c:
        for t in ("positions", "trades", "signals"):
            c.execute(f"DELETE FROM {t}")
        c.execute("UPDATE account SET balance=?, realized_pnl=0 WHERE id=1", (balance,))
    app._candle_cache.clear(); app._bad_symbols.clear()

def invariant(label, start=1000.0):
    a, pos = app.get_account(), app.get_positions()
    lhs = a["balance"] + sum(p["margin"] for p in pos)
    rhs = start + a["realized_pnl"]
    check(f"accounting invariant {label}", abs(lhs - rhs) < 1e-6, f"{lhs} != {rhs}")
    check(f"balance never negative {label}", a["balance"] >= -1e-9, a["balance"])

app.init_db()

ok, resp = app.apply_settings({"watchlist": ["BTC", "ETH"], "timeframe": "Min15", "scan_mode": "favorites"})
check("settings: save favorites + timeframe + mode", resp.get("ok") is None or ok == 200)
setup(["BTC_USDT", "ETH_USDT"])
ok, resp = app.apply_settings({"watchlist": ["BTC", "ETH"], "timeframe": "Min15", "scan_mode": "favorites"})
check("settings: accepted", ok == 200 and resp["scan_mode"] == "favorites", resp)
check("favorites limit is 50", app.WATCH_MAX == 50, app.WATCH_MAX)
big = [f"C{i}" for i in range(51)]
setup(["BTC_USDT"] + [f"C{i}_USDT" for i in range(51)])
ok, resp = app.apply_settings({"watchlist": big})
check("settings: 51 favorites rejected", ok == 400, resp)
ok, resp = app.apply_settings({"watchlist": big[:50]})
check("settings: 50 favorites accepted", ok == 200 and len(resp["watchlist"]) == 50, resp)
ok, resp = app.apply_settings({"scan_mode": "bogus"})
check("settings: bad scanner mode rejected", ok == 400, resp)
setup(["BTC_USDT", "ETH_USDT"])
app.apply_settings({"watchlist": ["BTC", "ETH"]})

# ---- 1. LONG entry ------------------------------------------------------------------------------
reset_db()
CANDLES["BTC_USDT"] = candles("up"); CANDLES["ETH_USDT"] = candles("down")
app.scan_once()
pos = {p["symbol"]: p for p in app.get_positions()}
check("LONG opened on bullish cross", "BTC_USDT" in pos and pos["BTC_USDT"]["side"] == "LONG", pos)
check("SHORT opened on bearish cross", "ETH_USDT" in pos and pos["ETH_USDT"]["side"] == "SHORT", pos)
btc = pos["BTC_USDT"]; close = CANDLES["BTC_USDT"][-2]["close"]
check("entry price = closed candle close", abs(btc["entry"] - close) < 1e-9, (btc["entry"], close))
check("margin $50, qty = 50*20/price", abs(btc["margin"] - 50) < 1e-9 and abs(btc["qty"] - 1000 / close) < 1e-9, btc)
acct = app.get_account()
check("balance = 1000 - 2*(50 + 0.4 fee)", abs(acct["balance"] - (1000 - 2 * 50.4)) < 1e-6, acct)
with app.db() as c:
    st = [r["status"] for r in c.execute("SELECT status FROM signals").fetchall()]
    opens = c.execute("SELECT COUNT(*) n FROM trades WHERE action='OPEN'").fetchone()["n"]
check("signals logged as TAKEN, 2 OPEN trades", st == ["TAKEN", "TAKEN"] and opens == 2, (st, opens))
invariant("after entries")

# ---- 2. no duplicate execution ------------------------------------------------------------------
app.scan_once(); app.scan_once()
with app.db() as c:
    n = c.execute("SELECT COUNT(*) n FROM trades").fetchone()["n"]
check("same candle is never executed twice", n == 2 and len(app.get_positions()) == 2, n)
app._candle_cache.clear(); app.scan_once()           # even a full cache wipe (restart) cannot duplicate it
with app.db() as c:
    n = c.execute("SELECT COUNT(*) n FROM trades").fetchone()["n"]
check("restart / cache wipe does not duplicate the trade", n == 2, n)

# ---- 3. opposite cross reverses (take profit) ---------------------------------------------------
TICKERS[0]["lastPrice"] = 103.0
CANDLES["BTC_USDT"] = candles("down", base=105.0)
app._candle_cache.clear(); app.scan_once()
pos = {p["symbol"]: p for p in app.get_positions()}
check("BTC LONG closed and reversed to SHORT", pos.get("BTC_USDT", {}).get("side") == "SHORT", pos)
with app.db() as c:
    cl = c.execute("SELECT * FROM trades WHERE symbol='BTC_USDT' AND action='CLOSE'").fetchone()
exit_px = CANDLES["BTC_USDT"][-2]["close"]
gross = (exit_px - close) * btc["qty"]; fee = btc["qty"] * exit_px * 0.0004
check("close PnL = gross - close fee", cl and abs(cl["pnl"] - (gross - fee)) < 1e-6, (cl and cl["pnl"], gross - fee))
invariant("after reverse")

# ---- 4. stop loss -------------------------------------------------------------------------------
reset_db()
CANDLES["BTC_USDT"] = candles("up"); setup(["BTC_USDT"]); app.apply_settings({"watchlist": ["BTC"]})
app.scan_once()
entry = app.get_positions()[0]["entry"]
TICKERS[0]["lastPrice"] = entry * 0.97          # -3% price move against a LONG (stop at -2%)
app.scan_once()
check("stop loss closes the position", app.get_positions() == [], app.get_positions())
with app.db() as c:
    why = c.execute("SELECT reason, price FROM trades WHERE action='CLOSE'").fetchone()
check("stop loss reason + fills at the worse price", why and "STOP LOSS" in why["reason"] and abs(why["price"] - entry * 0.97) < 1e-6, dict(why) if why else None)
invariant("after stop loss")

# ---- 5. liquidation (SL off) --------------------------------------------------------------------
reset_db(); old_sl = app.STOP_LOSS_PCT; app.STOP_LOSS_PCT = 0
CANDLES["BTC_USDT"] = candles("up"); setup(["BTC_USDT"]); app.scan_once()
entry = app.get_positions()[0]["entry"]
TICKERS[0]["lastPrice"] = entry * 0.90
app.scan_once()
with app.db() as c:
    why = c.execute("SELECT reason, pnl FROM trades WHERE action='CLOSE'").fetchone()
check("liquidation closes the position", app.get_positions() == [] and why and "LIQUIDATED" in why["reason"], dict(why) if why else None)
check("liquidation loss is capped at the margin", why and abs(why["pnl"] + 50) < 1e-6, why and why["pnl"])
invariant("after liquidation"); app.STOP_LOSS_PCT = old_sl

# ---- 6. position cap + small balance ------------------------------------------------------------
reset_db()
syms = [f"S{i}_USDT" for i in range(7)]
setup(syms); app.apply_settings({"watchlist": [x.replace("_USDT", "") for x in syms]})
for x in syms: CANDLES[x] = candles("up")
app.scan_once()
check("max 5 open positions", len(app.get_positions()) == 5, len(app.get_positions()))
with app.db() as c:
    sk = c.execute("SELECT COUNT(*) n FROM signals WHERE status='SKIPPED'").fetchone()["n"]
check("extra signals are logged as SKIPPED", sk == 2, sk)
invariant("after cap")
reset_db(balance=20.0)
CANDLES["S0_USDT"] = candles("up"); setup(["S0_USDT"]); app.apply_settings({"watchlist": ["S0"]}); app.scan_once()
p = app.get_positions()
check("low balance: enters with what is left (never negative)", len(p) == 1 and app.get_account()["balance"] >= 0, p)
invariant("low balance", start=20.0)

# ---- 7. forming candle is ignored ---------------------------------------------------------------
reset_db()
CANDLES["BTC_USDT"] = candles("up", forming_only=True); setup(["BTC_USDT"]); app.apply_settings({"watchlist": ["BTC"]})
app.scan_once()
check("a cross only inside the still-forming candle gives NO trade", app.get_positions() == [])

# ---- 8. scanner modes ---------------------------------------------------------------------------
reset_db()
allsyms = ["BTC_USDT", "ETH_USDT", "NEWCOIN_USDT", "OLD_USDT", "DEAD_USDT"]
setup(allsyms)
for x in allsyms: CANDLES[x] = candles("up", base=50.0 + len(x))
CANDLES["NEWCOIN_USDT"] = candles("up", n=14)                      # brand-new listing: only 14 candles of history
CONTRACTS.update({"NEWCOIN_USDT": {"state": 0, "new": True}, "DEAD_USDT": {"state": 3}})
app.apply_settings({"watchlist": ["BTC"], "scan_mode": "favorites"})
fetched_syms = []
orig = app.fetch_candles
app.fetch_candles = lambda sym, tf, count=0: (fetched_syms.append(sym), orig(sym, tf))[1]
app.scan_once()
check("FAVORITE MODE scans only favorites", set(fetched_syms) == {"BTC_USDT"}, fetched_syms)
reset_db(); fetched_syms.clear()
ok, resp = app.apply_settings({"scan_mode": "system"})
check("switch to SYSTEM SCANNER MODE", ok == 200 and resp["scan_mode"] == "system" and app.get_mode() == "system", resp)
app.scan_once()
check("SYSTEM MODE scans every active contract (incl. new listing)", set(fetched_syms) == {"BTC_USDT", "ETH_USDT", "NEWCOIN_USDT", "OLD_USDT"}, fetched_syms)
check("SYSTEM MODE skips delisted / offline contracts", "DEAD_USDT" not in fetched_syms)
pos = {p["symbol"] for p in app.get_positions()}
check("SYSTEM MODE trades coins that are not favorites (incl. new listing)", {"NEWCOIN_USDT", "OLD_USDT", "ETH_USDT"} <= pos, pos)
check("scanner stats report the universe", app.SCAN_STATE["mode"] == "system" and app.SCAN_STATE["universe"] == 4, app.SCAN_STATE)
invariant("system mode")
app.fetch_candles = orig
app.apply_settings({"scan_mode": "favorites"})

# ---- 9. MEXC errors never crash the scan --------------------------------------------------------
reset_db()
setup(["BTC_USDT", "ETH_USDT", "SOL_USDT"]); app.apply_settings({"watchlist": ["BTC", "ETH", "SOL"], "scan_mode": "system"})
CANDLES["BTC_USDT"] = candles("up")
def flaky(sym, tf, count=0):
    if sym == "ETH_USDT": raise app.MexcError(600, "parameter error")
    if sym == "SOL_USDT": raise RuntimeError("network down")
    return CANDLES[sym]
app.fetch_candles = flaky
try:
    app.scan_once(); crashed = False
except Exception as e:
    crashed = True; print(e)
check("code 600 / network errors do not crash the scan", not crashed)
check("BTC still traded, ETH skipped for 1h", [p["symbol"] for p in app.get_positions()] == ["BTC_USDT"] and app.is_bad("ETH_USDT"))
app.fetch_candles = orig

# ---- 10. market + chart endpoints ---------------------------------------------------------------
TICKERS[:] = [{"symbol": f"C{i}_USDT", "lastPrice": 1 + i, "riseFallRate": i / 1000, "amount24": 1000 * i,
               "high24Price": 2 + i, "lower24Price": 0.5, "fundingRate": 0.0001} for i in range(300)]
m = app.api_markets()
check("/api/markets returns ALL contracts (not only top 50)", m["count"] == 300 and len(m["markets"]) == 300, m["count"])
calls = []
def fake_klines(sym, interval=None, start=None, end=None, priority=False):
    calls.append(priority); return {"time": [1000 + 60 * i for i in range(5)], "open": [1] * 5, "close": [1] * 5,
                                    "high": [1] * 5, "low": [1] * 5, "vol": [1] * 5, "amount": [1] * 5}
app.fetch_klines = fake_klines
r1 = app.api_klines("BTC_USDT", "Min5", 200); r2 = app.api_klines("BTC_USDT", "Min5", 200)
check("chart candles are served; 2nd request comes from cache", len(r1["candles"]) == 5 and len(calls) == 1 and calls[0] is True, calls)


# ---- 11. new settings: EMA periods, exit logic, scan source ---------------------------------------
def expect(name, body, code):
    c_, r_ = app.apply_settings(body)
    check(name, c_ == code, (c_, r_))
    return r_
r = expect("settings: EMA 9/21 saved", {"ema_fast": 9, "ema_slow": 21}, 200)
check("settings: EMA 9/21 persisted + returned", app.get_strategy()["fast"] == 9 and r["ema_slow"] == 21, app.get_strategy())
expect("settings: fast >= slow rejected", {"ema_fast": 21, "ema_slow": 21}, 400)
expect("settings: only fast sent, but >= saved slow -> rejected", {"ema_fast": 30}, 400)
expect("settings: slow above max rejected", {"ema_slow": app.EMA_SLOW_MAX + 1}, 400)
expect("settings: fast below min rejected", {"ema_fast": 1}, 400)
expect("settings: non-number EMA rejected", {"ema_fast": "abc"}, 400)
expect("settings: fractional EMA rejected", {"ema_fast": 5.5}, 400)
expect("settings: bool EMA rejected", {"ema_fast": True}, 400)
check("rejected EMA settings did not change the saved ones", app.get_strategy()["fast"] == 9 and app.get_strategy()["slow"] == 21)
expect("settings: exit TP 1:1.8 saved", {"exit_mode": "tp", "tp_rr": 1.8}, 200)
st = app.get_strategy()
check("settings: exit mode + RR persisted", st["exit_mode"] == "tp" and st["tp_rr"] == 1.8, st)
expect("settings: bad exit mode rejected", {"exit_mode": "yolo"}, 400)
expect("settings: RR 0 rejected", {"tp_rr": 0}, 400)
expect("settings: RR 11 rejected", {"tp_rr": 11}, 400)
expect("settings: RR text rejected", {"tp_rr": "big"}, 400)
expect("settings: bad scan source rejected", {"sys_source": "random"}, 400)
for src in app.SYS_SOURCES:
    expect(f"settings: scan source {src} accepted", {"sys_source": src}, 200)
for tf_ in ("Min1", "Hour4"):
    expect(f"settings: timeframe {tf_} accepted", {"timeframe": tf_}, 200)
app.apply_settings({"ema_fast": 5, "ema_slow": 10, "exit_mode": "reverse", "tp_rr": 0.9, "sys_source": "gainers", "timeframe": "Min15"})
pl = app.strategy_payload()
check("payload: TP distance = SL% x RR", abs(pl["tp_pct"] - 2 * 0.9) < 1e-9 and pl["sys_top_n"] == 500, pl)

# ---- 12. SYSTEM SCANNER MODE scans only the TOP 30 of the chosen ranking ------------------------------
reset_db()
N = 45
syms45 = [f"S{i}_USDT" for i in range(N)]
TICKERS[:] = [{"symbol": s_, "lastPrice": 100.0, "riseFallRate": (i - 20) / 1000, "amount24": ((i * 7919) % N + 1) * 1000.0}
              for i, s_ in enumerate(syms45)]
for i, s_ in enumerate(syms45):
    CANDLES[s_] = candles("up")
    CONTRACTS[s_] = {"state": 0, "new": False, "created": ((i * 31) % N + 1) * 1000}
by = lambda key, rev: [s_ for _, s_ in sorted(((key(i), s_) for i, s_ in enumerate(syms45)), reverse=rev)][:30]
EXPECT = {"gainers": by(lambda i: (i - 20) / 1000, True), "losers": by(lambda i: (i - 20) / 1000, False),
          "turnover": by(lambda i: ((i * 7919) % N + 1), True), "new": by(lambda i: ((i * 31) % N + 1), True)}
check("test data: 4 rankings give 4 different top-30 sets", len({frozenset(v) for v in EXPECT.values()}) == 4)
fetched_syms = []
orig = app.fetch_candles
app.fetch_candles = lambda sym, tf, count=0: (fetched_syms.append(sym), orig(sym, tf))[1]
for src, want in EXPECT.items():
    reset_db(); fetched_syms.clear()
    app.apply_settings({"scan_mode": "system", "sys_source": src, "system_top_n": 30})
    app.scan_once()
    check(f"SYSTEM / {src}: scans exactly the top 30", len(fetched_syms) == 30 and set(fetched_syms) == set(want),
          (len(fetched_syms), sorted(set(fetched_syms) ^ set(want))))
    check(f"SYSTEM / {src}: scanner stats show 30 targets", app.SCAN_STATE["universe"] == 30 and len(app.SCAN_STATE["targets"]) == 30
          and app.SCAN_STATE["sys_source"] == src, app.SCAN_STATE)
# a coin that drops out of the ranking is still managed while a position is open on it
reset_db(); fetched_syms.clear()
app.apply_settings({"scan_mode": "system", "sys_source": "gainers", "system_top_n": 30})
app.paper_open("S0_USDT", "LONG", 100.0, "test position outside the top 30")
app.scan_once()
check("open position outside the top 30 is still scanned", "S0_USDT" in fetched_syms and len(fetched_syms) == 31, (len(fetched_syms), "S0_USDT" in fetched_syms))
invariant("top-30 scans")
# offline contracts and coins without candles never take a top-30 slot
reset_db(); fetched_syms.clear()
CONTRACTS["S44_USDT"] = {"state": 3, "new": False, "created": 1}          # best gainer, but delivered
app.scan_once()
check("offline contract is not in the top 30; the next coin takes its slot", "S44_USDT" not in fetched_syms and len(fetched_syms) == 30 and "S14_USDT" in fetched_syms, (len(fetched_syms), "S44_USDT" in fetched_syms))
CONTRACTS["S44_USDT"] = {"state": 0, "new": False, "created": ((44 * 31) % N + 1) * 1000}
app.fetch_candles = orig
app.apply_settings({"scan_mode": "favorites", "sys_source": "gainers"})

# ---- 13. TP logic: target take profit (1:0.9 and 1:1.8) vs. crossover -------------------------------------
def tp_case(rr, kind="up", mult_before=None, mult_hit=None):
    reset_db(); setup(["BTC_USDT"])
    CANDLES["BTC_USDT"] = candles(kind)
    app.apply_settings({"scan_mode": "favorites", "watchlist": ["BTC"], "exit_mode": "tp", "tp_rr": rr})
    app.scan_once()
    pos = app.get_positions()
    return pos[0] if pos else None
for rr, hold, hit in ((0.9, 1.012, 1.02), (1.8, 1.03, 1.04)):
    p = tp_case(rr)
    check(f"TP 1:{rr}: LONG opened", p is not None and p["side"] == "LONG", p)
    e = p["entry"]; target = e * (1 + 0.02 * rr)
    TICKERS[0]["lastPrice"] = e * hold
    app.scan_once()
    check(f"TP 1:{rr}: still open before the target", len(app.get_positions()) == 1)
    check(f"TP 1:{rr}: status shows the TP level", abs(app.tp_price("LONG", e, app.get_strategy()) - target) < 1e-9)
    TICKERS[0]["lastPrice"] = e * hit
    app.scan_once()
    with app.db() as c:
        cl = c.execute("SELECT * FROM trades WHERE action='CLOSE'").fetchone()
    check(f"TP 1:{rr}: closed at the target", app.get_positions() == [] and cl and abs(cl["price"] - target) < 1e-9 and "TAKE PROFIT" in cl["reason"], dict(cl) if cl else None)
    gross = p["qty"] * (target - e); fee = p["qty"] * target * 0.0004
    check(f"TP 1:{rr}: PnL = gross - close fee, positive", cl and abs(cl["pnl"] - (gross - fee)) < 1e-6 and cl["pnl"] > 0, cl and cl["pnl"])
    invariant(f"after TP {rr}")
    app.scan_once()
    check(f"TP 1:{rr}: same candle is not re-entered", app.get_positions() == [])
p = tp_case(0.9, "down")
check("TP: SHORT opened", p is not None and p["side"] == "SHORT", p)
e = p["entry"]; TICKERS[0]["lastPrice"] = e * 0.98; app.scan_once()
with app.db() as c:
    cl = c.execute("SELECT * FROM trades WHERE action='CLOSE'").fetchone()
check("TP: SHORT closes at entry x (1 - 1.8%)", app.get_positions() == [] and cl and abs(cl["price"] - e * 0.982) < 1e-9, dict(cl) if cl else None)
invariant("after SHORT TP")
# opposite cross is NOT an exit in TP mode
p = tp_case(0.9, "up"); e = p["entry"]; TICKERS[0]["lastPrice"] = e
CANDLES["BTC_USDT"] = candles("down", base=105.0); app._candle_cache.clear(); app.scan_once()
with app.db() as c:
    sg = c.execute("SELECT status, note FROM signals WHERE signal='SHORT'").fetchone()
    closes = c.execute("SELECT COUNT(*) n FROM trades WHERE action='CLOSE'").fetchone()["n"]
check("TP mode: opposite cross keeps the position open", [x["side"] for x in app.get_positions()] == ["LONG"] and closes == 0, (app.get_positions(), closes))
check("TP mode: opposite cross is logged as IGNORED", sg and sg["status"] == "IGNORED" and "TP mode" in sg["note"], dict(sg) if sg else None)
# stop loss still protects in TP mode
TICKERS[0]["lastPrice"] = e * 0.97; app.scan_once()
with app.db() as c:
    why = c.execute("SELECT reason FROM trades WHERE action='CLOSE'").fetchone()
check("TP mode: stop loss still works", app.get_positions() == [] and why and "STOP LOSS" in why["reason"], dict(why) if why else None)
invariant("after SL in TP mode")
# crossover mode never takes profit by itself
reset_db(); setup(["BTC_USDT"]); CANDLES["BTC_USDT"] = candles("up")
app.apply_settings({"watchlist": ["BTC"], "exit_mode": "reverse"}); app.scan_once()
e = app.get_positions()[0]["entry"]; TICKERS[0]["lastPrice"] = e * 1.03; app.scan_once()
check("crossover mode: no TP, position stays open until the opposite cross", len(app.get_positions()) == 1 and app.tp_price("LONG", e, app.get_strategy()) is None)

# ---- 14. configurable EMA crossover -----------------------------------------------------------------
reset_db(); setup(["BTC_USDT"]); CANDLES["BTC_USDT"] = candles("up")
app.apply_settings({"watchlist": ["BTC"], "exit_mode": "reverse", "ema_fast": 3, "ema_slow": 7}); app.scan_once()
closes = [c_["close"] for c_ in CANDLES["BTC_USDT"][:-1]]
with app.db() as c:
    sg = c.execute("SELECT ema5, ema10 FROM signals").fetchone()
    rs = c.execute("SELECT reason FROM trades WHERE action='OPEN'").fetchone()
check("EMA 3/7: signal stores the 3 / 7 EMA values", sg and abs(sg["ema5"] - app.ema(closes, 3)[-1]) < 1e-9 and abs(sg["ema10"] - app.ema(closes, 7)[-1]) < 1e-9, dict(sg) if sg else None)
check("EMA 3/7: trade reason names the periods", rs and "EMA 3/7" in rs["reason"], dict(rs) if rs else None)
reset_db(); CANDLES["BTC_USDT"] = candles("up", n=14)
app.apply_settings({"ema_fast": 12, "ema_slow": 30}); app.scan_once()
check("slow EMA 30 needs 32 candles: a 14-candle coin is skipped", app.get_positions() == [])
app.apply_settings({"ema_fast": 5, "ema_slow": 10}); app._candle_cache.clear(); app.scan_once()
check("back to EMA 5/10: the same coin trades", len(app.get_positions()) == 1)
for tf_ in ("Min1", "Hour4"):
    check(f"timeframe {tf_} is available", tf_ in app.SIGNAL_TFS)
st_ = app.status()
check("/api/status exposes the new settings", isinstance(st_, dict) and st_["settings"]["ema_fast"] == 5 and st_["settings"]["sys_sources"]
      and st_["settings"]["exit_mode"] == "reverse" and "tp_price" in (st_["positions"][0] if st_["positions"] else {"tp_price": 0}), st_ if not isinstance(st_, dict) else st_["settings"])

# =====================================================================================================
# ---- 15. entry filters: settings (ON/OFF switches + thresholds) -------------------------------------
#      (merged from test_filters.py so ONE command runs everything:  python test_execution.py)
# =====================================================================================================
def set_filters(trend=False, chop=False, volume=False, **extra):
    c_, r_ = app.apply_settings({"trend_filter": trend, "chop_filter": chop, "volume_filter": volume, **extra})
    assert c_ == 200, r_

code, _ = app.apply_settings({
    "trend_filter": True, "trend_ema": 100, "trend_timeframe": "Hour4",
    "chop_filter": True, "min_ema_gap_pct": 0.12, "adx_period": 20, "adx_min": 25,
    "volume_filter": True, "volume_mult": 2.5, "volume_lookback": 30})
f = app.get_filter_settings()
check("filters: configurable values are accepted", code == 200, code)
check("filters: trend settings persist", f["trend_filter"] and f["trend_ema"] == 100 and f["trend_timeframe"] == "Hour4", f)
check("filters: chop settings persist", f["chop_filter"] and f["min_ema_gap_pct"] == 0.12 and f["adx_period"] == 20 and f["adx_min"] == 25, f)
check("filters: volume settings persist", f["volume_filter"] and f["volume_mult"] == 2.5 and f["volume_lookback"] == 30, f)
code, _ = app.apply_settings({"trend_filter": False, "chop_filter": False, "volume_filter": False})
f = app.get_filter_settings()
check("filters: all three can be switched OFF", code == 200 and not f["trend_filter"] and not f["chop_filter"] and not f["volume_filter"], f)
check("filters: switching OFF keeps the thresholds", f["trend_ema"] == 100 and f["adx_min"] == 25 and f["volume_mult"] == 2.5, f)
app.apply_settings({"chop_filter": True})                       # what one tap on a single switch sends
f = app.get_filter_settings()
check("filters: a single switch changes only that filter", f["chop_filter"] and not f["trend_filter"] and not f["volume_filter"] and f["trend_ema"] == 100, f)
for bad in ({"trend_timeframe": "Min3"}, {"trend_ema": 1}, {"adx_period": 1}, {"volume_lookback": 201},
            {"volume_mult": 0}, {"trend_filter": "true"}, {"chop_filter": 1}):
    c_, _ = app.apply_settings(bad)
    check(f"filters: invalid value rejected {bad}", c_ == 400, c_)
set_filters(trend_ema=50, trend_timeframe="Min60", min_ema_gap_pct=0.05, adx_period=14, adx_min=20, volume_mult=1.0, volume_lookback=20)

# ---- 16. entry filters: logic (unit tests of evaluate_filters) ----------------------------------------
def closed_list(n=40, vol=100.0, last_vol=None, step=0.0, noise=0.0, price=100.0):
    out = []
    for i in range(n):
        c_ = price + step * i + (noise if i % 2 else -noise)
        out.append({"time": i * 900, "open": c_, "high": c_ + 0.3, "low": c_ - 0.3, "close": c_, "vol": vol, "amount": 1.0})
    if last_vol is not None:
        out[-1]["vol"] = last_vol
    return out

# Volume: cross candle volume must be ABOVE mult x the average of the previous `lookback` candles
set_filters(volume=True, volume_mult=1.0, volume_lookback=20)
ok_, note_ = app.evaluate_filters("X_USDT", "LONG", closed_list(last_vol=100.0), 101, 100, 100.0)
check("volume: equal to the average is NOT enough (must be greater)", not ok_ and note_.startswith("volume:"), (ok_, note_))
ok_, note_ = app.evaluate_filters("X_USDT", "LONG", closed_list(last_vol=101.0), 101, 100, 100.0)
check("volume: just above the average passes", ok_, (ok_, note_))
set_filters(volume=True, volume_mult=2.0, volume_lookback=20)
ok_, note_ = app.evaluate_filters("X_USDT", "SHORT", closed_list(last_vol=150.0), 99, 100, 100.0)
check("volume: 1.5x fails when 2x is required (reason shows the ratio)", not ok_ and "1.50x" in note_ and "2x" in note_, note_)
ok_, note_ = app.evaluate_filters("X_USDT", "SHORT", closed_list(last_vol=250.0), 99, 100, 100.0)
check("volume: 2.5x passes when 2x is required", ok_, note_)
ok_, note_ = app.evaluate_filters("X_USDT", "LONG", closed_list(n=10, last_vol=999.0), 101, 100, 100.0)
check("volume: too little history is rejected with a clear reason", not ok_ and "previous candles" in note_, note_)
set_filters()                                                   # everything OFF
ok_, note_ = app.evaluate_filters("X_USDT", "LONG", closed_list(last_vol=0.0), 100, 100, 100.0)
check("filters OFF: nothing is checked, signal passes", ok_ and note_ == "all filters passed", note_)

# Chop: EMA gap AND ADX
set_filters(chop=True, min_ema_gap_pct=0.05, adx_min=20, adx_period=14)
ok_, note_ = app.evaluate_filters("X_USDT", "LONG", closed_list(step=0.5, n=60), 100.02, 100.00, 100.0)
check("chop: EMA gap 0.02% < 0.05% is rejected", not ok_ and "EMA gap" in note_, note_)
trend_series = closed_list(n=60, step=0.5)
ok_, note_ = app.evaluate_filters("X_USDT", "LONG", trend_series, 101.0, 100.0, 100.0)
a_trend = app.adx([x["high"] for x in trend_series], [x["low"] for x in trend_series], [x["close"] for x in trend_series], 14)
check("chop: strong trend (high ADX) with a wide gap passes", ok_ and a_trend is not None and a_trend > 20, (ok_, note_, a_trend))
choppy = closed_list(n=60, noise=0.6)
a_chop = app.adx([x["high"] for x in choppy], [x["low"] for x in choppy], [x["close"] for x in choppy], 14)
ok_, note_ = app.evaluate_filters("X_USDT", "LONG", choppy, 101.0, 100.0, 100.0)
check("chop: sideways market (low ADX) is rejected even with a wide gap", not ok_ and "ADX" in note_ and a_chop < 20, (ok_, note_, a_chop))
ok_, note_ = app.evaluate_filters("X_USDT", "LONG", closed_list(n=12), 101.0, 100.0, 100.0)
check("chop: not enough candles for ADX is rejected", not ok_ and "not enough candles" in note_, note_)
set_filters(chop=True, min_ema_gap_pct=0.05, adx_min=0)
ok_, note_ = app.evaluate_filters("X_USDT", "LONG", choppy, 101.0, 100.0, 100.0)
check("chop: ADX threshold 0 lets the sideways case through (threshold is configurable)", ok_, note_)

# Trend: price vs EMA50 on the 1h chart
HTF_CALLS = []
def htf_klines(n=60, price=100.0):
    now_ = int(time.time()); base = now_ // 3600 * 3600 - n * 3600
    t_ = [base + i * 3600 for i in range(n)]
    return {"time": t_, "open": [price] * n, "close": [price] * n, "high": [price] * n, "low": [price] * n, "vol": [1.0] * n, "amount": [1.0] * n}
HTF = {"n": 60}
def fake_htf(sym, interval):
    HTF_CALLS.append((sym, interval)); return htf_klines(HTF["n"])
real_htf = app.fetch_htf; app.fetch_htf = fake_htf
set_filters(trend=True, trend_ema=50, trend_timeframe="Min60")
ok_, note_ = app.evaluate_filters("X_USDT", "LONG", closed_list(), 101, 100, 105.0)
check("trend: LONG above the 1h EMA50 passes", ok_, note_)
ok_, note_ = app.evaluate_filters("X_USDT", "LONG", closed_list(), 101, 100, 95.0)
check("trend: LONG below the 1h EMA50 is rejected", not ok_ and "no LONG" in note_ and "EMA50" in note_, note_)
ok_, note_ = app.evaluate_filters("X_USDT", "SHORT", closed_list(), 99, 100, 95.0)
check("trend: SHORT below the 1h EMA50 passes", ok_, note_)
ok_, note_ = app.evaluate_filters("X_USDT", "SHORT", closed_list(), 99, 100, 105.0)
check("trend: SHORT above the 1h EMA50 is rejected", not ok_ and "no SHORT" in note_, note_)
HTF["n"] = 30
ok_, note_ = app.evaluate_filters("X_USDT", "LONG", closed_list(), 101, 100, 105.0)
check("trend: fewer than 50 higher-timeframe candles is rejected", not ok_ and "not enough" in note_, note_)
HTF["n"] = 60; HTF_CALLS.clear()
set_filters(trend=True, volume=True, volume_mult=2.0, trend_ema=50, trend_timeframe="Min60")
ok_, note_ = app.evaluate_filters("X_USDT", "LONG", closed_list(last_vol=100.0), 101, 100, 105.0)
check("order: a cheap check (volume) fails BEFORE any higher-timeframe download", not ok_ and note_.startswith("volume") and HTF_CALLS == [], (note_, HTF_CALLS))
set_filters(trend=True, trend_ema=20, trend_timeframe="Min15")
HTF_CALLS.clear(); app.evaluate_filters("X_USDT", "LONG", closed_list(), 101, 100, 105.0)
check("trend: the saved timeframe is the one that is downloaded", HTF_CALLS == [("X_USDT", "Min15")], HTF_CALLS)
set_filters(trend_ema=50, trend_timeframe="Min60")

# ---- 17. entry filters through the whole scanner: SKIPPED logging, exits still allowed ----------------
def filt_world(kind="up", vol=100.0, **flt):
    reset_db(); setup(["BTC_USDT"])
    c_ = candles(kind, base=105.0 if kind == "down" else 100.0); c_[-2]["vol"] = vol; CANDLES["BTC_USDT"] = c_
    app.apply_settings({"scan_mode": "favorites", "watchlist": ["BTC"], "timeframe": "Min15", "ema_fast": 5, "ema_slow": 10,
                        "exit_mode": "reverse", "trend_filter": False, "chop_filter": False, "volume_filter": False, **flt})
def last_signal():
    with app.db() as c:
        r_ = c.execute("SELECT * FROM signals ORDER BY id DESC LIMIT 1").fetchone()
    return dict(r_) if r_ else None
def trade_actions():
    with app.db() as c:
        return [(r_["action"], r_["side"], r_["reason"]) for r_ in c.execute("SELECT * FROM trades ORDER BY id").fetchall()]

filt_world("up", vol=100.0, volume_filter=True, volume_mult=1.0)
app.scan_once(); sg = last_signal()
check("scan + volume filter fails: signal is logged SKIPPED with the reason", sg and sg["status"] == "SKIPPED" and "volume" in sg["note"], sg)
check("scan + volume filter fails: no position, no trade", app.get_positions() == [] and trade_actions() == [], trade_actions())
filt_world("up", vol=300.0, volume_filter=True, volume_mult=1.0)
app.scan_once(); sg = last_signal()
check("scan + volume filter passes: LONG is TAKEN and opened", sg and sg["status"] == "TAKEN" and [p["side"] for p in app.get_positions()] == ["LONG"], sg)
invariant("filtered entry")
# the opposite cross must still CLOSE the open position when the new (reverse) entry is blocked by a filter
filt_world("up")                                                          # filters OFF: LONG opens
app.scan_once()
check("exit-with-filter setup: LONG is open", [p["side"] for p in app.get_positions()] == ["LONG"])
TICKERS[0]["lastPrice"] = 100.0
c_ = candles("down", base=105.0); c_[-2]["vol"] = 100.0; CANDLES["BTC_USDT"] = c_
app.apply_settings({"volume_filter": True, "volume_mult": 1.0}); app._candle_cache.clear(); app.scan_once()
sg = last_signal(); acts = trade_actions()
check("opposite cross closes the position even though the filter rejects the new entry", app.get_positions() == [] and [a_[0] for a_ in acts] == ["OPEN", "CLOSE"], acts)
check("...and the signal is logged SKIPPED (closed old, entry skipped)", sg and sg["status"] == "SKIPPED" and sg["note"].startswith("closed opposite position; entry skipped - volume"), sg)
invariant("exit allowed, entry skipped")
# chop + trend through the scanner as well
filt_world("up", chop_filter=True, min_ema_gap_pct=10.0)
app.scan_once(); sg = last_signal()
check("scan + chop filter fails: SKIPPED with a chop reason", sg and sg["status"] == "SKIPPED" and "chop" in sg["note"] and app.get_positions() == [], sg)
filt_world("up", trend_filter=True, trend_ema=50, trend_timeframe="Min60")
HTF["n"] = 60; app.fetch_htf = lambda sym, interval: htf_klines(60, price=500.0)        # price far BELOW the 1h EMA50
app.scan_once(); sg = last_signal()
check("scan + trend filter fails (price below 1h EMA50): LONG SKIPPED", sg and sg["status"] == "SKIPPED" and "trend" in sg["note"] and app.get_positions() == [], sg)
filt_world("up", trend_filter=True, trend_ema=50, trend_timeframe="Min60")
app.fetch_htf = lambda sym, interval: htf_klines(60, price=50.0)                         # price far ABOVE the 1h EMA50
app.scan_once()
check("scan + trend filter passes (price above 1h EMA50): LONG opens", [p["side"] for p in app.get_positions()] == ["LONG"], last_signal())
app.fetch_htf = real_htf
set_filters()

# ---- 18. NEW exit mode "both": Auto close on Cross OR TP hit -------------------------------------------
check('exit modes: "both" is supported', app.EXIT_MODES == ("reverse", "tp", "both", "tp_lock"), app.EXIT_MODES)
r = expect('settings: exit mode "both" saved', {"exit_mode": "both", "tp_rr": 1.8}, 200)
check('settings: "both" is persisted and returned', app.get_strategy()["exit_mode"] == "both" and r["exit_mode"] == "both" and r["tp_rr"] == 1.8, r)
expect("settings: unknown exit mode still rejected", {"exit_mode": "cross"}, 400)
st_both = {"exit_mode": "both", "tp_rr": 0.9}
check("both: take-profit target is defined (same level as TP mode)", abs(app.tp_price("LONG", 100.0, st_both) - 101.8) < 1e-9 and abs(app.tp_price("SHORT", 100.0, st_both) - 98.2) < 1e-9)
check("tp: take-profit target is defined", app.tp_price("LONG", 100.0, {"exit_mode": "tp", "tp_rr": 0.9}) is not None)
check("reverse: no take-profit target", app.tp_price("LONG", 100.0, {"exit_mode": "reverse", "tp_rr": 0.9}) is None)

def both_world(rr=0.9, mode="both", **flt):
    filt_world("up", exit_mode=mode, tp_rr=rr, **flt); app.scan_once()
    return app.get_positions()[0]
p = both_world()
e = p["entry"]; target = e * (1 + 0.02 * 0.9)
TICKERS[0]["lastPrice"] = e * 1.01
app.scan_once()
check("both: still open below the TP target", len(app.get_positions()) == 1)
TICKERS[0]["lastPrice"] = e * 1.02
app.scan_once()
with app.db() as c:
    cl = c.execute("SELECT * FROM trades WHERE action='CLOSE'").fetchone()
check("both: TP hit closes at the target with a profit", app.get_positions() == [] and cl and abs(cl["price"] - target) < 1e-9 and "TAKE PROFIT" in cl["reason"] and cl["pnl"] > 0, dict(cl) if cl else None)
invariant("both: after TP")
app.scan_once()
check("both: same candle is not re-entered after the TP", app.get_positions() == [])
# opposite cross BEFORE the target: closes AND reverses (filters pass)
p = both_world(); e = p["entry"]; TICKERS[0]["lastPrice"] = e * 1.005
c_ = candles("down", base=105.0); CANDLES["BTC_USDT"] = c_; app._candle_cache.clear(); app.scan_once()
acts = trade_actions(); sg = last_signal()
check("both: opposite cross before TP closes the LONG and reverses to SHORT", [p_["side"] for p_ in app.get_positions()] == ["SHORT"] and [a_[0] for a_ in acts] == ["OPEN", "CLOSE", "OPEN"], acts)
check("both: the cross close is logged as an opposite-crossover exit, not a take profit", "Opposite EMA" in acts[1][2] and "TAKE PROFIT" not in acts[1][2], acts[1])
check("both: that signal is TAKEN (not IGNORED)", sg and sg["status"] == "TAKEN", sg)
invariant("both: cross reverse")
# opposite cross with a failing filter: still closes (exit), but the reverse entry is skipped
p = both_world(); e = p["entry"]; TICKERS[0]["lastPrice"] = e * 1.005          # below the TP target, so only the cross can close it
c_ = candles("down", base=105.0); c_[-2]["vol"] = 100.0; CANDLES["BTC_USDT"] = c_
app.apply_settings({"volume_filter": True, "volume_mult": 1.0}); app._candle_cache.clear(); app.scan_once()
sg = last_signal()
check("both: cross closes the position even if the filter blocks the reverse entry", app.get_positions() == [] and sg and sg["status"] == "SKIPPED" and "closed opposite position" in sg["note"], (app.get_positions(), sg))
# "tp" must still ignore the cross (regression), even with a failing filter configured
p = both_world(mode="tp"); e = p["entry"]; TICKERS[0]["lastPrice"] = e
c_ = candles("down", base=105.0); c_[-2]["vol"] = 100.0; CANDLES["BTC_USDT"] = c_
app.apply_settings({"volume_filter": True, "volume_mult": 1.0}); app._candle_cache.clear(); app.scan_once()
sg = last_signal()
check("tp: the opposite cross is still IGNORED (position stays open)", [p_["side"] for p_ in app.get_positions()] == ["LONG"] and sg and sg["status"] == "IGNORED", (app.get_positions(), sg))
# stop loss still protects in both mode
p = both_world(); e = p["entry"]; TICKERS[0]["lastPrice"] = e * 0.97; app.scan_once()
with app.db() as c:
    why = c.execute("SELECT reason FROM trades WHERE action='CLOSE'").fetchone()
check("both: stop loss still works", app.get_positions() == [] and why and "STOP LOSS" in why["reason"], dict(why) if why else None)
# SHORT side in both mode
filt_world("down", exit_mode="both", tp_rr=0.9); app.scan_once(); p = app.get_positions()[0]; e = p["entry"]
TICKERS[0]["lastPrice"] = e * 0.98; app.scan_once()
with app.db() as c:
    cl = c.execute("SELECT * FROM trades WHERE action='CLOSE'").fetchone()
check("both: SHORT closes at the TP target", p["side"] == "SHORT" and app.get_positions() == [] and cl and abs(cl["price"] - e * 0.982) < 1e-9, dict(cl) if cl else None)
filt_world("up", exit_mode="both", tp_rr=0.9); app.scan_once(); stp = app.status()
check("/api/status: position carries tp_price and exit_mode both", stp["settings"]["exit_mode"] == "both" and stp["positions"][0]["tp_price"] is not None, stp["settings"]["exit_mode"])
app.apply_settings({"exit_mode": "reverse"})

# ---- 19. leverage (1x - 125x), saved in the database ---------------------------------------------------
check("leverage: default comes from the LEVERAGE env (20)", app.get_leverage() == 20, app.get_leverage())
r = expect("leverage: 10x saved", {"leverage": 10}, 200)
check("leverage: persisted and returned", app.get_leverage() == 10 and r["leverage"] == 10 and r["leverage_max"] == 125, r)
for ok_v in (1, 125, "50", 20.0):
    expect(f"leverage: {ok_v!r} accepted", {"leverage": ok_v}, 200)
for bad_v in (0, 126, -5, "abc", 5.5, True, None, 1000):
    expect(f"leverage: {bad_v!r} rejected", {"leverage": bad_v}, 400)
check("leverage: rejected values did not change the saved one", app.get_leverage() == 20, app.get_leverage())
check("leverage: liquidation distance follows the leverage",
      abs(app.liq_price("LONG", 100.0, 10) - 90.5) < 1e-9 and abs(app.liq_price("SHORT", 100.0, 10) - 109.5) < 1e-9 and abs(app.liq_price("LONG", 100.0, 125) - 99.7) < 1e-9)
app.apply_settings({"leverage": 10}); filt_world("up"); app.scan_once(); p = app.get_positions()[0]
check("leverage: bot entries use the saved leverage (10x)", p["leverage"] == 10 and abs(p["qty"] - 50 * 10 / p["entry"]) < 1e-9, p)
invariant("leverage 10x")
app.apply_settings({"leverage": 50}); filt_world("up"); app.scan_once(); p = app.get_positions()[0]; e = p["entry"]
check("leverage: bot entries use 50x", p["leverage"] == 50 and abs(p["qty"] - 50 * 50 / e) < 1e-9, p)
app.apply_settings({"leverage": 5})                              # changing it later must NOT move the open position's liquidation
check("leverage: an open position keeps its own leverage and liquidation level", abs(app.liq_price("LONG", e, p["leverage"]) - e * (1 - (1 / 50 - 0.005))) < 1e-9)
TICKERS[0]["lastPrice"] = e * 0.984                              # -1.6%: past the 50x liquidation (-1.5%) but not the 2% stop loss
app.scan_once()
with app.db() as c:
    why = c.execute("SELECT reason FROM trades WHERE action='CLOSE'").fetchone()
check("leverage: 50x position is liquidated at -1.5% even after the setting dropped to 5x", app.get_positions() == [] and why and "LIQUIDATED" in why["reason"], dict(why) if why else None)
invariant("liquidation at own leverage")
app.apply_settings({"leverage": 20})
check("leverage: /api/status reports it", app.status()["leverage"] == 20 and app.status()["settings"]["leverage"] == 20)

# ---- 20. manual orders: POST /api/order (Buy / Sell) and POST /api/close ----------------------------------
app.apply_settings({"exit_mode": "reverse", "leverage": 20})
reset_db(); setup(["BTC_USDT", "ETH_USDT", "SOL_USDT"], price=100.0)
code, r = app.place_order({"symbol": "BTC_USDT", "side": "LONG", "margin": 100})
check("order: market LONG accepted", code == 200 and r["ok"] and r["price"] == 100.0, (code, r))
pos = {p_["symbol"]: p_ for p_ in app.get_positions()}
b = pos.get("BTC_USDT", {})
check("order: position = margin 100, 20x, qty = notional / price, entry = live price", b and b["side"] == "LONG" and b["margin"] == 100 and b["leverage"] == 20 and abs(b["qty"] - 20.0) < 1e-9 and b["entry"] == 100.0, b)
check("order: balance = 1000 - margin - opening fee", abs(app.get_account()["balance"] - (1000 - 100 - 2000 * 0.0004)) < 1e-9, app.get_account())
check("order: the response includes the liquidation price", abs(r["position"]["liq_price"] - app.liq_price("LONG", 100.0, 20)) < 1e-9, r["position"])
with app.db() as c:
    t = c.execute("SELECT * FROM trades WHERE action='OPEN'").fetchone()
check("order: logged as a manual OPEN trade", t and "Manual market order" in t["reason"], dict(t) if t else None)
invariant("manual order")
code, r = app.place_order({"symbol": "BTC_USDT", "side": "SHORT", "margin": 10})
check("order: a second position on the same coin is refused (409)", code == 409, (code, r))
code, r = app.place_order({"symbol": "eth", "side": "sell", "margin": 50, "leverage": 5})
e_ = {p_["symbol"]: p_ for p_ in app.get_positions()}.get("ETH_USDT", {})
check("order: 'sell' + coin 'eth' + own leverage 5x -> SHORT ETH_USDT at 5x", code == 200 and e_.get("side") == "SHORT" and e_.get("leverage") == 5 and abs(e_["qty"] - 2.5) < 1e-9, (code, r))
check("order: the saved leverage setting is not changed by a per-order leverage", app.get_leverage() == 20)
invariant("manual orders x2")
for name, body, want in (("bad side", {"symbol": "SOL", "side": "HOLD", "margin": 10}, 400), ("missing side", {"symbol": "SOL", "margin": 10}, 400),
                         ("margin 0", {"symbol": "SOL", "side": "LONG", "margin": 0}, 400), ("negative margin", {"symbol": "SOL", "side": "LONG", "margin": -5}, 400),
                         ("margin text", {"symbol": "SOL", "side": "LONG", "margin": "lots"}, 400), ("margin bool", {"symbol": "SOL", "side": "LONG", "margin": True}, 400),
                         ("margin NaN", {"symbol": "SOL", "side": "LONG", "margin": float("nan")}, 400),
                         ("margin below MIN_MARGIN", {"symbol": "SOL", "side": "LONG", "margin": 0.5}, 400),
                         ("leverage 0", {"symbol": "SOL", "side": "LONG", "margin": 10, "leverage": 0}, 400), ("leverage 200", {"symbol": "SOL", "side": "LONG", "margin": 10, "leverage": 200}, 400),
                         ("invalid symbol", {"symbol": "", "side": "LONG", "margin": 10}, 400), ("not a dict", [1, 2], 400),
                         ("coin not on MEXC", {"symbol": "NOPE", "side": "LONG", "margin": 10}, 404)):
    code, r = app.place_order(body)
    check(f"order: {name} rejected ({want})", code == want and len(app.get_positions()) == 2, (code, r))
with app.db() as c:
    bal = c.execute("SELECT balance FROM account").fetchone()["balance"]
code, r = app.place_order({"symbol": "SOL", "side": "LONG", "margin": bal + 1})
check("order: margin above the available balance is refused and nothing changes", code == 400 and "Not enough balance" in r["error"] and abs(app.get_account()["balance"] - bal) < 1e-9, (code, r))
reset_db(balance=100.0); setup(["BTC_USDT"], price=100.0)
code, r = app.place_order({"symbol": "BTC_USDT", "side": "LONG", "margin": 99.2})
check("order: the largest margin that still covers the opening fee works", code == 200 and app.get_account()["balance"] >= 0, (code, r))
invariant("max margin order", start=100.0)
reset_db(); setup(["BTC_USDT"] + [f"S{i}_USDT" for i in range(5)], price=100.0)
for i in range(5):
    app.paper_open(f"S{i}_USDT", "LONG", 100.0, "bot position")
check("bot cap: a 6th BOT entry is blocked at 5 positions", app.paper_open("X_USDT", "LONG", 100.0, "bot") is False and len(app.get_positions()) == 5)
code, r = app.place_order({"symbol": "BTC_USDT", "side": "LONG", "margin": 20})
check("order: a manual order is your decision and ignores the bot's position cap", code == 200 and len(app.get_positions()) == 6, (code, r))
check("order: stop loss protects manual positions too", app.check_risk({"BTC_USDT": 97.0}) == 1 and "BTC_USDT" not in {p_["symbol"] for p_ in app.get_positions()})
invariant("manual + cap")

# quick close
reset_db(); setup(["BTC_USDT", "ETH_USDT"], price=100.0)
app.place_order({"symbol": "BTC_USDT", "side": "LONG", "margin": 100}); qty_ = app.get_positions()[0]["qty"]
TICKERS[0]["lastPrice"] = 101.0
stx = app.status(); px = stx["positions"][0]
check("status: live mark price + live unrealized PnL + ROI for the position card", px["mark_price"] == 101.0 and abs(px["unrealized_pnl"] - qty_ * 1.0) < 1e-9 and abs(px["roi_pct"] - qty_ / 100 * 100) < 1e-9 and px["leverage"] == 20 and px["liq_price"] and px["sl_price"], px)
code, r = app.close_position({"symbol": "BTC_USDT"})
exp_net = qty_ * 1.0 - qty_ * 101.0 * 0.0004
check("close: market close returns the net PnL (gross - close fee)", code == 200 and abs(r["pnl"] - exp_net) < 1e-9 and r["price"] == 101.0, (code, r, exp_net))
check("close: position removed, balance + realized updated", app.get_positions() == [] and abs(app.get_account()["realized_pnl"] - (exp_net - 2000 * 0.0004)) < 1e-9, app.get_account())
with app.db() as c:
    t = c.execute("SELECT * FROM trades WHERE action='CLOSE'").fetchone()
check("close: logged as a manual close", t and "Manual close" in t["reason"], dict(t) if t else None)
invariant("manual close")
code, _ = app.close_position({"symbol": "BTC_USDT"}); check("close: nothing open on that coin -> 404", code == 404, code)
code, _ = app.close_position({"symbol": ""}); check("close: invalid symbol -> 400", code == 400, code)
code, _ = app.close_position("BTC"); check("close: bad body -> 400", code == 400, code)
app.place_order({"symbol": "ETH_USDT", "side": "SHORT", "margin": 100}); TICKERS[1]["lastPrice"] = 90.0
code, r = app.close_position({"symbol": "eth"})
check("close: a SHORT closes in profit when price falls", code == 200 and r["pnl"] > 0, (code, r))
invariant("manual SHORT close")
# the bot's opposite cross also manages a manual position (reverse mode)
filt_world("up"); app.scan_once()
check("manual + bot: a manual position is a normal position for the scanner", len(app.get_positions()) == 1)

# ---- 21. TRAILING STOP --------------------------------------------------------------------------------
app.apply_settings({"exit_mode": "reverse", "leverage": 20, "trailing_stop": False})
check("trail: off by default", app.get_trail_settings()["trailing_stop"] is False)
r = expect("trail: settings saved", {"trailing_stop": True, "trail_activate_pct": 1.0, "trail_distance_pct": 0.5}, 200)
check("trail: persisted + returned", app.get_trail_settings() == {"trailing_stop": True, "trail_activate_pct": 1.0, "trail_distance_pct": 0.5} and r["trail"]["trail_distance_pct"] == 0.5, r.get("trail"))
for bad_ in ({"trailing_stop": "yes"}, {"trailing_stop": 1}, {"trail_activate_pct": 0}, {"trail_distance_pct": 51}, {"trail_distance_pct": "x"}, {"trail_activate_pct": True}):
    expect(f"trail: invalid {bad_} rejected", bad_, 400)
check("trail: rejected values changed nothing", app.get_trail_settings()["trail_activate_pct"] == 1.0)
check("trail UI state: OFF is explicit", app.trail_status("LONG", 100.0, 120.0, {"trailing_stop": False, "trail_activate_pct": 1, "trail_distance_pct": 1}) == "OFF")
check("trail UI state: WAITING before activation", app.trail_status("LONG", 100.0, 100.5, app.get_trail_settings()) == "WAITING")
check("trail UI state: ACTIVE after activation", app.trail_status("LONG", 100.0, 102.0, app.get_trail_settings()) == "ACTIVE")
a_, s_ = app.trail_levels("LONG", 100.0, 100.5, app.get_trail_settings())
check("trail levels: not armed below +1%", abs(a_ - 101.0) < 1e-9 and s_ is None, (a_, s_))
a_, s_ = app.trail_levels("LONG", 100.0, 102.0, app.get_trail_settings())
check("trail levels: armed at +2% peak -> stop 0.5% behind (101.49)", abs(s_ - 102.0 * 0.995) < 1e-9, s_)
a_, s_ = app.trail_levels("SHORT", 100.0, 98.0, app.get_trail_settings())
check("trail levels: SHORT mirror (stop above the low)", abs(a_ - 99.0) < 1e-9 and abs(s_ - 98.0 * 1.005) < 1e-9, (a_, s_))
check("trail levels: off -> nothing", app.trail_levels("LONG", 100.0, 120.0, {"trailing_stop": False, "trail_activate_pct": 1, "trail_distance_pct": 1}) == (None, None))

def trail_world(kind="up", **kw):
    filt_world(kind, **kw); app.scan_once(); return app.get_positions()[0]
def last_close():
    with app.db() as c:
        r_ = c.execute("SELECT * FROM trades WHERE action='CLOSE' ORDER BY id DESC LIMIT 1").fetchone()
    return dict(r_) if r_ else None
def peak_of():
    return app.get_positions()[0]["peak"]
# LONG: arm, ride up, pull back -> closed in profit at the trail level
p = trail_world(); e = p["entry"]
check("trail: peak starts at the entry", abs(peak_of() - e) < 1e-9)
TICKERS[0]["lastPrice"] = e * 1.005; app.scan_once()
check("trail: below activation nothing happens, peak follows price", len(app.get_positions()) == 1 and abs(peak_of() - e * 1.005) < 1e-9)
TICKERS[0]["lastPrice"] = e * 1.02; app.scan_once()
check("trail: armed at +2%, position still open", len(app.get_positions()) == 1 and abs(peak_of() - e * 1.02) < 1e-9)
TICKERS[0]["lastPrice"] = e * 1.0150; app.scan_once()
check("trail: small pullback above the trail level (+1.49%) keeps it open, peak does not go down", len(app.get_positions()) == 1 and abs(peak_of() - e * 1.02) < 1e-9)
st_ = app.status()["positions"][0]
check("trail: /api/status exposes active price + explicit ACTIVE state", abs(st_["trail_price"] - e * 1.02 * 0.995) < 1e-9 and abs(st_["trail_arm"] - e * 1.01) < 1e-9 and st_["trail_status"] == "ACTIVE", st_)
check("trail: /api/status exposes saved trailing settings", app.status()["trail"]["trailing_stop"] is True, app.status().get("trail"))
TICKERS[0]["lastPrice"] = e * 1.025; app.scan_once()
check("trail: new high ratchets the peak up", abs(peak_of() - e * 1.025) < 1e-9)
TICKERS[0]["lastPrice"] = e * 1.0190; app.scan_once()
cl = last_close(); lvl = e * 1.025 * 0.995
check("trail: price falls through the trail level -> TRAILING STOP closes in profit", len(app.get_positions()) == 0 and cl and "TRAILING STOP" in cl["reason"] and cl["pnl"] > 0, cl)
check("trail: fill is the trail level or worse for us (never better)", cl and cl["price"] <= lvl + 1e-9, (cl and cl["price"], lvl))
invariant("trailing stop long")
# SHORT
p = trail_world("down"); e = p["entry"]
TICKERS[0]["lastPrice"] = e * 0.97; app.scan_once()
check("trail SHORT: armed, still open, peak = lowest price", len(app.get_positions()) == 1 and abs(peak_of() - e * 0.97) < 1e-9)
TICKERS[0]["lastPrice"] = e * 0.97 * 1.006; app.scan_once()
cl = last_close()
check("trail SHORT: price rises 0.6% off the low -> closed in profit", app.get_positions() == [] and cl and "TRAILING STOP" in cl["reason"] and cl["pnl"] > 0, cl)
invariant("trailing stop short")
# before activation the normal stop loss still protects
p = trail_world(); e = p["entry"]; TICKERS[0]["lastPrice"] = e * 0.97; app.scan_once()
check("trail: not armed -> normal STOP LOSS closes the trade", last_close() and "STOP LOSS" in last_close()["reason"], last_close())
# disabled: a big run-up and full reversal is NOT stopped by a trail
app.apply_settings({"trailing_stop": False})
p = trail_world(); e = p["entry"]
TICKERS[0]["lastPrice"] = e * 1.03; app.scan_once(); TICKERS[0]["lastPrice"] = e * 1.0; app.scan_once()
check("trail OFF: no trailing close (position stays open)", len(app.get_positions()) == 1 and app.status()["positions"][0]["trail_price"] is None)
app.apply_settings({"trailing_stop": True})
# TP first in "both" mode when the target is reached before any pullback
p = trail_world(exit_mode="both", tp_rr=0.9); e = p["entry"]
TICKERS[0]["lastPrice"] = e * 1.02; app.scan_once()
check('trail + "both": TP target (+1.8%) wins when reached', last_close() and "TAKE PROFIT" in last_close()["reason"], last_close())
# manual positions are trailed too, and old positions without a stored peak do not crash
app.apply_settings({"exit_mode": "reverse"}); app.CURRENT_STRAT.update(app.get_strategy())   # check_risk reads the snapshot the scanner refreshes each scan
reset_db(); setup(["BTC_USDT"], price=100.0)
app.place_order({"symbol": "BTC_USDT", "side": "LONG", "margin": 100})
with app.db() as c: c.execute("UPDATE positions SET peak=NULL")
check("trail: position with NULL peak (old database) is handled", app.check_risk({"BTC_USDT": 102.0}) == 0 and abs(app.get_positions()[0]["peak"] - 102.0) < 1e-9)
check("trail: manual position is trailed (closes after a 0.6% pullback from the peak)", app.check_risk({"BTC_USDT": 101.3}) == 1 and "TRAILING" in last_close()["reason"], last_close())
invariant("manual trailing")
app.apply_settings({"trailing_stop": False})

print("\n%s" % ("ALL CHECKS PASSED" if not FAILS else f"{len(FAILS)} CHECK(S) FAILED: {FAILS}"))

# ---- 18. Multi-timeframe Supertrend safety ---------------------------------------------------------
check("Supertrend default mapping: 1m to 3m", app.DEFAULT_ST_MAP.get("Min1") == "Min3")
check("Supertrend default mapping: 3m to 5m", app.DEFAULT_ST_MAP.get("Min3") == "Min5")
check("Supertrend default mapping: 5m to 15m", app.DEFAULT_ST_MAP.get("Min5") == "Min15")
check("Supertrend default mapping: 30m to 1h", app.DEFAULT_ST_MAP.get("Min30") == "Min60")
check("Supertrend default mapping: 1h to 4h", app.DEFAULT_ST_MAP.get("Min60") == "Hour4")
check("Supertrend default mapping: 4h to 1d", app.DEFAULT_ST_MAP.get("Hour4") == "Day1")
check("Supertrend default mapping: 1d to 1w", app.DEFAULT_ST_MAP.get("Day1") == "Week1")
check("Supertrend default mapping: 1w to 1M", app.DEFAULT_ST_MAP.get("Week1") == "Month1")
# Incomplete HTF bars are excluded even when their direction could change intrabar.
future_start = int(time.time()) // 3600 * 3600
mock_htf = [{"time": future_start - 3600, "open": 10, "high": 11, "low": 9, "close": 10, "vol": 1},
            {"time": future_start, "open": 10, "high": 100, "low": 1, "close": 90, "vol": 1}]
orig_fetch_htf = app.fetch_htf
app.fetch_htf = lambda sym, interval: mock_htf
confirmed = app.fetch_confirmed_htf("BTC_USDT", "Min60")
check("Supertrend HTF helper excludes the currently forming candle", all(x["time"] < future_start for x in confirmed), confirmed)
app.fetch_htf = orig_fetch_htf
ok, resp = app.apply_settings({"timeframe": "Min1", "supertrend_filter": True, "supertrend_atr_period": 10, "supertrend_multiplier": 3.0, "supertrend_timeframe": "Min3", "system_top_n": 500})
check("Supertrend settings and TOP 500 limit are accepted", ok == 200 and app.get_filter_settings()["supertrend_filter"] and app.get_filter_settings()["system_top_n"] == 500, resp)
ok, resp = app.apply_settings({"timeframe": "Min1", "supertrend_timeframe": "Min1"})
check("Supertrend rejects a same/lower timeframe", ok == 400, resp)
# A custom mapping is remembered independently for each signal timeframe.
app.apply_settings({"timeframe":"Min1", "supertrend_timeframe":"Min3"})
app.apply_settings({"timeframe":"Min5", "supertrend_timeframe":"Min15"})
app.CURRENT_TF["key"] = "Min1"
map_1m = app.get_filter_settings()["supertrend_timeframe"]
app.CURRENT_TF["key"] = "Min5"
map_5m = app.get_filter_settings()["supertrend_timeframe"]
check("Custom Supertrend mappings persist per trading timeframe", map_1m == "Min3" and map_5m == "Min15", (map_1m, map_5m))
app.apply_settings({"supertrend_filter": False, "supertrend_timeframe": "", "scan_mode": "favorites"})


# Direct direction validation: the filter confirms but never creates a signal.
def _st_series(direction):
    arr=[]; price=100.0
    for i in range(40):
        price += 0.8 if direction == "UP" else -0.8
        arr.append({"time": i*900, "open": price-0.2, "high": price+0.3, "low": price-0.3, "close": price, "vol": 1.0, "amount": 1.0})
    return arr
orig_confirmed = app.fetch_confirmed_htf
_ST_DIR = ["UP"]
app.fetch_confirmed_htf = lambda sym, tf: _st_series("UP")
app.apply_settings({"timeframe":"Min1", "trend_filter":False, "chop_filter":False, "volume_filter":False,
                    "supertrend_filter":True, "supertrend_timeframe":"Min3", "supertrend_atr_period":10, "supertrend_multiplier":3})
app.CURRENT_TF.update(key="Min1", label="1m")
pass_long, note_long = app.evaluate_filters("BTC_USDT", "LONG", _st_series("UP"), 101, 100, 101)
block_short, note_short = app.evaluate_filters("BTC_USDT", "SHORT", _st_series("UP"), 99, 100, 99)
check("Supertrend bullish confirms BUY", pass_long and "passed" in note_long, note_long)
check("Supertrend bullish blocks SELL", not block_short and "blocks SHORT" in note_short, note_short)
app.fetch_confirmed_htf = lambda sym, tf: _st_series("DOWN")
_ST_DIR[0] = "DOWN"
block_long, note_long = app.evaluate_filters("BTC_USDT", "LONG", _st_series("DOWN"), 101, 100, 101)
pass_short, note_short = app.evaluate_filters("BTC_USDT", "SHORT", _st_series("DOWN"), 99, 100, 99)
check("Supertrend bearish blocks BUY", not block_long and "blocks LONG" in note_long, note_long)
check("Supertrend bearish confirms SELL", pass_short and "passed" in note_short, note_short)
app.fetch_confirmed_htf = orig_confirmed
app.apply_settings({"supertrend_filter":False, "supertrend_timeframe":"", "scan_mode":"favorites"})

sys.exit(1 if FAILS else 0)
