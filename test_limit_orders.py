"""Paper limit orders: validation, pending storage, fill at the limit price, cancel, LIVE refusal."""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "limit.db")
import app  # noqa: E402

app.init_db()
PX = {"v": 0.2525}
app._ticker_price = lambda s: PX["v"]
B = {"symbol": "WLD_USDT", "margin": 10, "leverage": 20, "type": "limit"}

def pos(sym="WLD_USDT"):
    with app.db() as c:
        r = c.execute("SELECT * FROM positions WHERE symbol=?", (sym,)).fetchone()
        return dict(r) if r else None

# validation
assert app.place_order({**B, "side": "LONG", "limit_price": 0.26})[0] == 400          # buy limit above market
assert app.place_order({**B, "side": "SHORT", "limit_price": 0.24})[0] == 400         # sell limit below market
assert app.place_order({**B, "side": "LONG", "limit_price": "abc"})[0] == 400
assert app.place_order({**B, "side": "LONG", "limit_price": -1})[0] == 400
assert app.place_order({**B, "side": "LONG", "margin": 1e9, "limit_price": 0.25})[0] == 400

# place buy limit -> pending, no position, no balance change
with app.db() as c: bal0 = c.execute("SELECT balance FROM account WHERE id=1").fetchone()["balance"]
code, j = app.place_order({**B, "side": "LONG", "limit_price": 0.25})
assert code == 200 and j["pending"] and j["order"]["limit_price"] == 0.25, (code, j)
assert pos() is None and len(app.limit_orders_list()) == 1
assert app.place_order({**B, "side": "LONG", "limit_price": 0.249})[0] == 409          # one pending per coin

app.check_limit_orders(); assert pos() is None and len(app.limit_orders_list()) == 1   # price still above limit
PX["v"] = 0.2490                                                                       # gaps through the limit
app.check_limit_orders()
p = pos(); assert p and p["side"] == "LONG" and abs(p["entry"] - 0.25) < 1e-12, p      # filled AT the limit, never better
assert not app.limit_orders_list()
with app.db() as c: bal1 = c.execute("SELECT balance FROM account WHERE id=1").fetchone()["balance"]
assert bal1 < bal0 - 9.99                                                              # margin + fee reserved only at fill
assert app.place_order({**B, "side": "LONG", "limit_price": 0.24})[0] == 409           # position already open

# sell limit + cancel
PX["v"] = 1.0
code, j = app.place_order({**B, "symbol": "ABC_USDT", "side": "SHORT", "limit_price": 1.05})
assert code == 200; oid = j["order"]["id"]
PX["v"] = 1.06; assert app.cancel_limit_order({"id": oid})[0] == 200
app.check_limit_orders(); assert pos("ABC_USDT") is None, "cancelled order must never fill"
assert app.cancel_limit_order({"id": oid})[0] == 404

# sell limit fills when price rises to it
PX["v"] = 1.0; code, j = app.place_order({**B, "symbol": "ABC_USDT", "side": "SHORT", "limit_price": 1.05}); assert code == 200
PX["v"] = 1.06; app.check_limit_orders()
p = pos("ABC_USDT"); assert p and p["side"] == "SHORT" and abs(p["entry"] - 1.05) < 1e-12, p

# market orders are unchanged
PX["v"] = 2.0; code, j = app.place_order({"symbol": "XYZ_USDT", "side": "LONG", "margin": 10, "leverage": 10})
assert code == 200 and not j.get("pending") and abs(j["position"]["entry"] - 2.0) < 1e-12

# LIVE mode refuses limit orders (a deferred fill would become a real market order)
app.live_exchanges.REQUESTED = True
PX["v"] = 3.0; code, j = app.place_order({**B, "symbol": "LIVE_USDT", "side": "LONG", "limit_price": 2.9})
assert code == 400 and "paper-only" in j["error"], (code, j)
print("LIMIT ORDER TESTS PASSED")
