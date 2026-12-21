"""A closed opposite 5m EMA cross closes the position (TP exit); the same cross may reverse if the 4h filter allows. Offline."""
import os, sys, tempfile
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), 'x5.db'), PAPER_START_BALANCE='1000', LIVE_TRADING='false')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
app.CURRENT_STRAT.update(app.get_strategy()); app.CURRENT_TF.update(key='Min5', label='5m')
app.five_minute_levels = lambda sym, side, price, st=None: ((price * 0.98, None) if side == 'LONG' else (price * 1.02, None))
FAIL = []
def check(name, cond):
    print(('PASS  ' if cond else 'FAIL  ') + name)
    if not cond: FAIL.append(name)
def up(sym, i): return [{'time': k * 14400, 'close': 100.0 + k} for k in range(30)]
def down(sym, i): return [{'time': k * 14400, 'close': 200.0 - k} for k in range(30)]
def pos(sym):
    with app.db() as c: r = c.execute("SELECT side FROM positions WHERE symbol=?", (sym,)).fetchone()
    return r['side'] if r else None
def last_close_reason(sym):
    with app.db() as c: r = c.execute("SELECT reason FROM trades WHERE symbol=? AND action='CLOSE' ORDER BY id DESC LIMIT 1", (sym,)).fetchone()
    return r['reason'] if r else None
def fire(sym, side, t, price):
    app.handle_signal(sym, side, [{'time': t, 'close': price, 'vol': 1.0}], 1.0, 0.9, "")

# LONG open, 4h bearish: opposite 5m cross (SELL) closes it AND reverses to SHORT (4h bearish allows SELL)
app.fetch_confirmed_htf = down
app.paper_open('AAA_USDT', 'LONG', 100.0, 'test'); app.clear_lock('AAA_USDT')
fire('AAA_USDT', 'SHORT', 1000, 101.0)
check('5m opposite cross closed the LONG', 'LONG' != pos('AAA_USDT') and '5m' in (last_close_reason('AAA_USDT') or ''))
check('and reversed to SHORT (4h bearish allows SELL)', pos('AAA_USDT') == 'SHORT')

# SHORT open, 4h bearish: opposite cross (BUY) closes it, but 4h bearish blocks the BUY -> stays flat
app.paper_open('BBB_USDT', 'SHORT', 100.0, 'test'); app.clear_lock('BBB_USDT')
fire('BBB_USDT', 'LONG', 2000, 99.0)
check('SHORT closed by 5m cross', '5m' in (last_close_reason('BBB_USDT') or ''))
check('BUY blocked by 4h bearish: bot stays flat', pos('BBB_USDT') is None)
with app.db() as c: st = c.execute("SELECT status,note FROM signals WHERE symbol='BBB_USDT'").fetchone()
check('signal logged SKIPPED with closed-opposite note', st['status'] == 'SKIPPED' and 'closed opposite position' in st['note'])

# same-side cross never closes
app.paper_open('CCC_USDT', 'LONG', 100.0, 'test'); app.clear_lock('CCC_USDT')
fire('CCC_USDT', 'LONG', 3000, 101.0)
check('same-side cross: position kept', pos('CCC_USDT') == 'LONG')

# switch off -> old behaviour (hold until 15m/30m)
app.EXIT_5M_CROSS = False
app.paper_open('DDD_USDT', 'LONG', 100.0, 'test'); app.clear_lock('DDD_USDT')
fire('DDD_USDT', 'SHORT', 4000, 99.0)
check('EXIT_5M_CROSS=false: HOLD, position kept', pos('DDD_USDT') == 'LONG')
app.EXIT_5M_CROSS = True

# backup monitor: manage_mtf_exits checks 5m first
seen = []
app.one_hour_opposite_warning = lambda s, side: False
app.ema_timeframe_exit_confirmed = lambda s, side, tf, o=None: (seen.append(tf), tf == 'Min5')[1]
app.paper_open('EEE_USDT', 'LONG', 100.0, 'test')
app.manage_mtf_exits({'EEE_USDT': 100.5})
check('monitor checks 5m first and closes on it', seen[0] == 'Min5' and pos('EEE_USDT') is None and '5m' in last_close_reason('EEE_USDT'))

print('\nALL PASS' if not FAIL else f'\n{len(FAIL)} FAILED: {FAIL}')
sys.exit(1 if FAIL else 0)
