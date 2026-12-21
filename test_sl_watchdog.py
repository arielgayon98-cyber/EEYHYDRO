"""SL watchdog: every real exchange position must carry a stop-loss. Offline (fake CCXT client + stubbed exchange layer)."""
import os, sys, tempfile
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), 'wd.db'), PAPER_START_BALANCE='1000', LIVE_TRADING='true',
                  DASHBOARD_PASSWORD='x', LIVE_EXCHANGE='bybit', BYBIT_API_KEY='k', BYBIT_API_SECRET='s',
                  SL_WATCHDOG_GRACE='0', SL_WATCHDOG_MAX_FAILS='3')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import live_exchanges as lx
import app
app.init_db()
FAIL = []
def check(name, cond):
    print(('PASS  ' if cond else 'FAIL  ') + name)
    if not cond: FAIL.append(name)

# ---------------- A) adapter: attach_stop on an already-open, unprotected Bybit position ----------------
class Fake:
    def __init__(self, mark=57.851, confirm=True):
        self.calls = []; self.mark = mark; self.confirm = confirm; self.info = {'positionIdx': 0, 'avgPrice': '58.93', 'markPrice': str(mark)}
        self.markets = {'SOL/USDT:USDT': {'id': 'SOLUSDT', 'base': 'SOL', 'quote': 'USDT', 'settle': 'USDT', 'swap': True, 'linear': True,
                        'active': True, 'contractSize': 1, 'limits': {}}}
    def load_markets(self): return self.markets
    def price_to_precision(self, s, p): return f'{float(p):.3f}'
    def fetch_positions(self, syms=None, params=None):
        return [{'symbol': 'SOL/USDT:USDT', 'contracts': 4.0, 'side': 'long', 'entryPrice': 58.93, 'markPrice': self.mark, 'info': dict(self.info)}]
    def privatePostV5PositionTradingStop(self, req):
        self.calls.append(req)
        if self.confirm: self.info['stopLoss'] = req['stopLoss']
    def close(self): pass

lx.EXCHANGE = 'bybit'
f = Fake(); lx._client = lambda: f
r = lx.attach_stop('SOL_USDT', 'LONG', 57.75)
req = f.calls[0]
check('attach_stop sends a position-level stop only', abs(float(req['stopLoss']) - 57.75) < 1e-9 and 'takeProfit' not in req and req['positionIdx'] == 0)
check('attach_stop verified on the exchange', r['ok'] is True)
f = Fake(confirm=False); lx._client = lambda: f
try: lx.attach_stop('SOL_USDT', 'LONG', 57.75); check('unconfirmed stop raises', False)
except lx.LiveError: check('unconfirmed stop raises', True)
f = Fake(mark=57.0); lx._client = lambda: f
try: lx.attach_stop('SOL_USDT', 'LONG', 57.75); check('stop beyond mark is refused', False)
except lx.LiveError as e: check('stop beyond mark is refused (no API call)', 'beyond mark' in str(e) and not f.calls)
lx.open_position  # symbol exists
lx._OPENING.clear(); lx._opening_add('SOL_USDT')
check('opening guard sees in-flight entry', lx.is_opening('SOL_USDT') and not lx.is_opening('ETH_USDT'))
lx._opening_done('SOL_USDT'); check('opening guard released', not lx.is_opening('SOL_USDT'))

# ---------------- B) app watchdog logic with a stubbed exchange layer ----------------
class Ex:
    def __init__(self, items, ok=True):
        self.items = items; self.ok = ok; self.attached = []; self.closed = []; self.attach_error = None
    def positions(self, force=False): return {'ok': self.ok, 'items': self.items, 'error': None if self.ok else 'boom'}
    def attach_stop(self, sym, side, stop):
        if self.attach_error: raise lx.LiveError(self.attach_error)
        self.attached.append((sym, side, stop))
        for it in self.items:
            if it['symbol'] == sym: it['sl'] = stop
    def close_position(self, sym, side, price):
        self.closed.append((sym, side)); self.items[:] = [i for i in self.items if i['symbol'] != sym]
    def is_opening(self, sym): return False
    REQUESTED = True; LiveError = lx.LiveError; MARGIN = 5; MAX_LEVERAGE = 5; MAX_POSITIONS = 3; EXCHANGE = 'hyrotrader'
    def blocked_reason(self): return None

def item(sym, side, entry, mark, sl=None, lev=5):
    return {'symbol': sym, 'side': side, 'entry': entry, 'mark': mark, 'sl': sl, 'leverage': lev}

def fresh(ex):
    app.live_exchanges = ex; app._wd_first_seen.clear(); app._wd_fails.clear(); app.WATCHDOG_STATE['events'].clear()
    app.SL_WATCHDOG = True; app.SL_WATCHDOG_GRACE = 0.0; app.SL_WATCHDOG_MAX_FAILS = 3; app.STOP_LOSS_PCT = 2.0

# two unprotected longs that are still inside their stop distance
ex = Ex([item('SOL_USDT', 'LONG', 58.93, 58.5), item('ETH_USDT', 'LONG', 1529.67, 1520.0)]); fresh(ex)
app.sl_watchdog_once()
got = {a[0]: a for a in ex.attached}
check('SOL stop attached below entry', 'SOL_USDT' in got and abs(got['SOL_USDT'][2] - 58.93 * 0.98) < 1e-6)
check('ETH stop attached below entry', 'ETH_USDT' in got and abs(got['ETH_USDT'][2] - 1529.67 * 0.98) < 1e-6)
check('both stops are on the loss side of the mark', got['SOL_USDT'][2] < 58.5 and got['ETH_USDT'][2] < 1520.0)
check('nothing closed when attach works', not ex.closed)
check('event log records the attach', any('SL ATTACHED' in e['msg'] for e in app.WATCHDOG_STATE['events']))

# the real screenshot case: SOL long 58.93 (mark 57.851) is inside its 2% stop; ETH long 1529.67 (mark 1490.57) is already past it
ex = Ex([item('SOL_USDT', 'LONG', 58.93, 57.851), item('ETH_USDT', 'LONG', 1529.67, 1490.57)]); fresh(ex)
app.sl_watchdog_once()
check('screenshot SOL: stop attached', [a[0] for a in ex.attached] == ['SOL_USDT'])
check('screenshot ETH: already past its stop -> closed (default)', ex.closed == [('ETH_USDT', 'LONG')])

# rescue mode keeps the position but puts an emergency stop just beyond the mark
ex = Ex([item('ETH_USDT', 'LONG', 1529.67, 1490.57)]); fresh(ex); app.SL_WATCHDOG_BEYOND = 'rescue'; app.SL_WATCHDOG_RESCUE_PCT = 1.0
app.sl_watchdog_once(); app.SL_WATCHDOG_BEYOND = 'close'
check('rescue mode: not closed, stop = mark - 1%', not ex.closed and ex.attached and abs(ex.attached[0][2] - 1490.57 * 0.99) < 1e-6)

# protected position is left alone
ex = Ex([item('SOL_USDT', 'LONG', 58.93, 57.851, sl=57.0)]); fresh(ex); app.sl_watchdog_once()
check('protected position: no action', not ex.attached and not ex.closed)

# SHORT gets a stop ABOVE entry
ex = Ex([item('SOL_USDT', 'SHORT', 58.0, 58.2)]); fresh(ex); app.sl_watchdog_once()
check('SHORT stop is above entry', ex.attached and ex.attached[0][2] > 58.0)

# stop distance is clamped inside 80% of liquidation distance at high leverage (20x: liq ~4.5%)
ex = Ex([item('SOL_USDT', 'LONG', 100.0, 100.0, lev=50)]); fresh(ex); app.STOP_LOSS_PCT = 5.0; app.sl_watchdog_once()
check('SL clamped inside liquidation distance at 50x', ex.attached and 100.0 - ex.attached[0][2] < 1.9)

# price already beyond the stop -> flatten immediately
ex = Ex([item('SOL_USDT', 'LONG', 58.93, 57.0)]); fresh(ex); app.sl_watchdog_once()
check('price already past the stop: position closed at market', ex.closed == [('SOL_USDT', 'LONG')] and not ex.attached)

# attach keeps failing -> retries then flatten on the 3rd failure
ex = Ex([item('SOL_USDT', 'LONG', 58.93, 57.851)]); fresh(ex); ex.attach_error = 'exchange rejected'
app.sl_watchdog_once(); app.sl_watchdog_once()
check('2 failures: still open, retrying', not ex.closed)
app.sl_watchdog_once()
check('3rd failure: flattened', ex.closed == [('SOL_USDT', 'LONG')])

# grace period respected, then acted on
ex = Ex([item('SOL_USDT', 'LONG', 58.93, 57.851)]); fresh(ex); app.SL_WATCHDOG_GRACE = 3600.0; app.sl_watchdog_once()
check('inside grace window: no action yet', not ex.attached and 'LONG SOL_USDT' in app.WATCHDOG_STATE['unprotected'])

# an entry in flight is never touched
ex = Ex([item('SOL_USDT', 'LONG', 58.93, 57.851)]); fresh(ex); ex.is_opening = lambda s: True; app.sl_watchdog_once()
check('entry in flight: untouched', not ex.attached and not ex.closed)

# unreadable exchange -> never act
ex = Ex([item('SOL_USDT', 'LONG', 58.93, 57.0)], ok=False); fresh(ex); app.sl_watchdog_once()
check('exchange read failed: no action', not ex.attached and not ex.closed and app.WATCHDOG_STATE['last_error'])

# disabled / not live
ex = Ex([item('SOL_USDT', 'LONG', 58.93, 57.851)]); fresh(ex); app.SL_WATCHDOG = False; app.sl_watchdog_once()
check('SL_WATCHDOG=false: no action', not ex.attached)
ex = Ex([item('SOL_USDT', 'LONG', 58.93, 57.851)]); fresh(ex); ex.REQUESTED = False; app.sl_watchdog_once()
check('paper mode: watchdog idle', not ex.attached)

# tracked live position uses the bot's own stored stop and keeps the DB in sync
ex = Ex([item('SOL_USDT', 'LONG', 58.93, 57.851)]); fresh(ex)
with app.db() as c:
    c.execute("""INSERT INTO positions(symbol,side,qty,entry,margin,leverage,opened_at,unrealized_pnl,peak,sl_level,live)
                 VALUES('SOL_USDT','LONG',4,58.93,4.72,5,'2026-12-21T00:00:00Z',0,58.93,57.5,1)""")
app.sl_watchdog_once()
with app.db() as c: row = c.execute("SELECT sl_level,protection_status FROM positions WHERE symbol='SOL_USDT'").fetchone()
check('tracked position: bot stop level reused', ex.attached and abs(ex.attached[0][2] - 57.5) < 1e-9)
check('tracked position: DB protection status updated', row['protection_status'] == 'VERIFIED')

# tracked position that cannot be protected is closed through the normal path (DB row removed)
ex = Ex([item('SOL_USDT', 'LONG', 58.93, 57.0)]); fresh(ex)
with app.db() as c:
    c.execute("DELETE FROM positions"); c.execute("""INSERT INTO positions(symbol,side,qty,entry,margin,leverage,opened_at,unrealized_pnl,peak,sl_level,live)
                 VALUES('SOL_USDT','LONG',4,58.93,4.72,5,'2026-12-21T00:00:00Z',0,58.93,NULL,1)""")
app.live_exchanges.close_position = lambda sym, side, price: (ex.closed.append((sym, side)), 57.0)[1]
app.sl_watchdog_once()
with app.db() as c: n = c.execute("SELECT COUNT(*) n FROM positions").fetchone()['n']
check('tracked position flattened via _close: DB row removed', ex.closed and n == 0)

print('\nALL PASS' if not FAIL else f'\n{len(FAIL)} FAILED: {FAIL}')
sys.exit(1 if FAIL else 0)
