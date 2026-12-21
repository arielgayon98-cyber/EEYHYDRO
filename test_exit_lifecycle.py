"""Audit: an exchange position the bot did not open is ADOPTED, gets an SL, and is then closed by the TP/exit rules. Offline."""
import os, sys, tempfile, time
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), 'lc.db'), PAPER_START_BALANCE='1000')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import live_exchanges as lx
import app
app.init_db()
FAIL = []
def check(n, c):
    print(('PASS  ' if c else 'FAIL  ') + n)
    if not c: FAIL.append(n)

class Ex:
    REQUESTED = True; LiveError = lx.LiveError; MAX_POSITIONS = 5; MAX_LEVERAGE = 5; MARGIN = 5; EXCHANGE = 'hyrotrader'
    def __init__(self, items): self.items = items; self.attached = []; self.closed = []
    def positions(self, force=False): return {'ok': True, 'items': self.items}
    def attach_stop(self, sym, side, stop):
        self.attached.append((sym, side, stop))
        for i in self.items:
            if i['symbol'] == sym: i['sl'] = stop
    def close_position(self, sym, side, price):
        self.closed.append((sym, side)); self.items[:] = [i for i in self.items if i['symbol'] != sym]; return None
    def is_open(self, sym, side): return any(i['symbol'] == sym and i['side'] == side for i in self.items)
    def is_opening(self, sym): return False
    def blocked_reason(self): return None
def item(sym, side, entry, mark, sl=None):
    return {'symbol': sym, 'side': side, 'qty': 4.0, 'contracts': 4.0, 'entry': entry, 'mark': mark, 'sl': sl, 'tp': None,
            'leverage': 5, 'margin': 4.72, 'protection_status': 'PROTECTED' if sl else 'UNPROTECTED'}
def local(sym):
    with app.db() as c:
        r = c.execute("SELECT * FROM positions WHERE symbol=?", (sym,)).fetchone()
    return dict(r) if r else None
def reset(ex):
    app.live_exchanges = ex; app._wd_first_seen.clear(); app._wd_fails.clear(); app.WATCHDOG_STATE['events'].clear()
    app.SL_WATCHDOG = True; app.SL_WATCHDOG_GRACE = 0.0; app.ADOPT_EXCHANGE_POSITIONS = True; app.STOP_LOSS_PCT = 2.0
    with app.db() as c: c.execute("DELETE FROM positions")

# 1) the screenshot situation: real SOL long on the exchange, NOTHING in the bot's own list, no SL on the exchange
ex = Ex([item('SOL_USDT', 'LONG', 58.93, 58.5)]); reset(ex)
check('before: bot is blind to the position', local('SOL_USDT') is None)
app.sl_watchdog_once()
row = local('SOL_USDT')
check('adopted: now tracked as a live position', row and row['live'] == 1 and row['side'] == 'LONG' and abs(row['entry'] - 58.93) < 1e-9)
check('adopted position got an exchange SL', ex.attached and abs(ex.attached[0][2] - 58.93 * 0.98) < 1e-6)
check('local SL level matches the exchange SL', row and abs(local('SOL_USDT')['sl_level'] - 58.93 * 0.98) < 1e-6)
app.sl_watchdog_once()
with app.db() as c: n = c.execute("SELECT COUNT(*) n FROM positions WHERE symbol='SOL_USDT'").fetchone()['n']
check('second pass does not duplicate', n == 1 and len(ex.attached) == 1)

# 2) no close while nothing says close
app.get_trail_settings = lambda: {'smart_profit_lock': False, 'trailing_stop': False, 'trail_distance_pct': 1.0}
app.trail_levels = lambda side, entry, peak, ts: (None, None)
app.one_hour_opposite_warning = lambda s, side: False
app.ema_timeframe_exit_confirmed = lambda s, side, tf, o=None: False
app.check_risk({'SOL_USDT': 60.0}); app.manage_mtf_exits({'SOL_USDT': 60.0})
check('in profit, no exit signal: position stays open', local('SOL_USDT') is not None and not ex.closed)

# 3) 15m primary opposite cross takes profit through the REAL exchange close
seen = []
app.ema_timeframe_exit_confirmed = lambda s, side, tf, o=None: (seen.append(tf), tf == 'Min15')[1]
app.manage_mtf_exits({'SOL_USDT': 60.0})
check('15m primary opposite cross closes the adopted position on the exchange', ex.closed == [('SOL_USDT', 'LONG')])
check('and removes it from the local list, with the 15m reason', local('SOL_USDT') is None)
with app.db() as c: why = c.execute("SELECT reason,pnl FROM trades WHERE symbol='SOL_USDT' AND action='CLOSE'").fetchone()
check('close recorded as a winner', why and '15m primary' in why['reason'] and why['pnl'] > 0)
check('15m primary is checked first', seen[0] == 'Min15')

# 4) 30m fallback works when 15m is quiet
ex = Ex([item('ETH_USDT', 'LONG', 1500.0, 1520.0, sl=1470.0)]); reset(ex)
app.sl_watchdog_once()
app.ema_timeframe_exit_confirmed = lambda s, side, tf, o=None: tf == 'Min30'
app.manage_mtf_exits({'ETH_USDT': 1520.0})
check('30m fallback exit closes it', ex.closed == [('ETH_USDT', 'LONG')])

# 5) local SL still protects an adopted position that already has an exchange SL
ex = Ex([item('XRP_USDT', 'LONG', 2.0, 2.0, sl=1.96)]); reset(ex)
app.sl_watchdog_once(); app.ema_timeframe_exit_confirmed = lambda *a, **k: False
check('adopted with the exchange SL kept as local SL', abs(local('XRP_USDT')['sl_level'] - 1.96) < 1e-9 and not ex.attached)
app.check_risk({'XRP_USDT': 1.95})
check('price through the SL: bot closes it', ex.closed == [('XRP_USDT', 'LONG')])

# 6) switch off
ex = Ex([item('SOL_USDT', 'SHORT', 58.0, 58.0)]); reset(ex); app.ADOPT_EXCHANGE_POSITIONS = False
app.sl_watchdog_once()
check('ADOPT_EXCHANGE_POSITIONS=false: not adopted', local('SOL_USDT') is None)
app.ADOPT_EXCHANGE_POSITIONS = True

# 7) the exit detector itself, on real closed 5m candles (no stubs): a cross AFTER the open counts, one BEFORE it does not
import importlib
from datetime import datetime, timezone
importlib.reload  # (keep the real function: re-import from a fresh module state)
src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'app.py')).read()
ns = {}
exec(compile(src[src.index('def ema_timeframe_exit_confirmed'):src.index('def fifteen_minute_exit_confirmed')], 'x', 'exec'), app.__dict__, ns)
real_exit = ns['ema_timeframe_exit_confirmed']
t0 = (int(time.time()) // 900) * 900 - 900 * 60
def cndl(closes): return [{'time': t0 + i * 900, 'close': c, 'open': c, 'high': c, 'low': c, 'vol': 1} for i, c in enumerate(closes)]
closes = [100 + i for i in range(30)] + [129 - 2 * k for k in range(1, 12)]       # up then down: EMA2 crosses below EMA4 near the end
app.fetch_closed_candles = lambda sym, tf, count, as_of=None: cndl(closes)
open_before = datetime.fromtimestamp(t0 + 25 * 900, timezone.utc).isoformat()    # opened while still rising
open_after = datetime.fromtimestamp(t0 + 40 * 900, timezone.utc).isoformat()     # opened after the cross already happened
check('real detector: LONG opened before the down-cross -> exit confirmed', real_exit('SOL_USDT', 'LONG', 'Min15', open_before) is True)
check('real detector: cross older than the open is ignored', real_exit('SOL_USDT', 'LONG', 'Min15', open_after) is False)
check('real detector: SHORT is not exited by a down-cross', real_exit('SOL_USDT', 'SHORT', 'Min15', open_before) is False)

print('\nALL PASS' if not FAIL else f'\n{len(FAIL)} FAILED: {FAIL}')
sys.exit(1 if FAIL else 0)
