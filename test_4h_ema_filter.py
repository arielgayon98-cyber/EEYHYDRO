"""4h EMA trend filter: no BUY while the closed 4h EMA is bearish, no SELL while it is bullish. Offline."""
import os, sys, tempfile
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), 'f4h.db'), PAPER_START_BALANCE='1000')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()

def candles(closes):
    return [{'time': i * 14400, 'close': float(c)} for i, c in enumerate(closes)]
UP = candles([100 + i for i in range(30)])
DOWN = candles([200 - i for i in range(30)])
FAIL = []
def check(name, cond):
    print(('PASS  ' if cond else 'FAIL  ') + name)
    if not cond: FAIL.append(name)

seen = []
def feed(data):
    def f(sym, interval):
        seen.append(interval)
        if isinstance(data, Exception): raise data
        return data
    return f

# trend classification
check('rising closes -> BULLISH', app.ema_4h_trend_from_candles(UP, 2, 4) == 'BULLISH')
check('falling closes -> BEARISH', app.ema_4h_trend_from_candles(DOWN, 2, 4) == 'BEARISH')
check('too few candles -> None', app.ema_4h_trend_from_candles(UP[:3], 2, 4) is None)

# gate truth table
app.fetch_confirmed_htf = feed(UP)
ok, n = app.ema_4h_check('X_USDT', 'LONG');  check('4h bullish: BUY allowed', ok)
ok, n = app.ema_4h_check('X_USDT', 'SHORT'); check('4h bullish: SELL blocked', (not ok) and 'BULLISH' in n)
app.fetch_confirmed_htf = feed(DOWN)
ok, n = app.ema_4h_check('X_USDT', 'SHORT'); check('4h bearish: SELL allowed', ok)
ok, n = app.ema_4h_check('X_USDT', 'LONG');  check('4h bearish: BUY blocked', (not ok) and 'BEARISH' in n)
check('only the 4h timeframe is read', set(seen) == {'Hour4'})

# fail closed
app.fetch_confirmed_htf = feed(RuntimeError('down'))
ok, n = app.ema_4h_check('X_USDT', 'LONG'); check('4h data error: entry blocked', (not ok) and 'unavailable' in n)
app.fetch_confirmed_htf = feed(UP[:3])
ok, n = app.ema_4h_check('X_USDT', 'LONG'); check('4h not enough candles: entry blocked', (not ok) and 'not enough' in n)
app.fetch_confirmed_htf = feed(app.RateLimited(429, 'rate limited'))
try:
    app.ema_4h_check('X_USDT', 'LONG'); check('rate limit is re-raised for retry', False)
except app.RateLimited:
    check('rate limit is re-raised for retry', True)

# wired into evaluate_filters (what handle_signal uses) and into the decision record
app.fetch_confirmed_htf = feed(DOWN)
ok, n = app.evaluate_filters('X_USDT', 'LONG', [{'time': 0}], 1.0, 0.9, 100.0)
check('evaluate_filters blocks BUY on bearish 4h', (not ok) and 'BEARISH' in n)
check('decision code is EMA_4H_TREND', app.LAST_DECISION.get('code') == 'EMA_4H_TREND')
ok, n = app.evaluate_filters('X_USDT', 'SHORT', [{'time': 0}], 0.9, 1.0, 100.0)
check('evaluate_filters allows SELL on bearish 4h', ok)

# end to end: a blocked cross is logged SKIPPED, no position opens; an allowed one opens
app.CURRENT_TF.update(key='Min5', label='5m')
app.process_signal('AAA_USDT', 'LONG', 1000, 1.0, 0.9, 10.0, 100.0, *app.evaluate_filters('AAA_USDT', 'LONG', [{'time': 1000}], 1.0, 0.9, 100.0))
with app.db() as c:
    st = c.execute("SELECT status,note FROM signals WHERE symbol='AAA_USDT'").fetchone()
    npos = c.execute("SELECT COUNT(*) n FROM positions WHERE symbol='AAA_USDT'").fetchone()['n']
check('blocked BUY: signal SKIPPED and no position', st['status'] == 'SKIPPED' and npos == 0)

# filter OFF switch
app.EMA_4H_FILTER = False
ok, n = app.ema_4h_check('X_USDT', 'LONG'); check('EMA_4H_FILTER=false disables the gate', ok)
app.EMA_4H_FILTER = True

# periods follow the strategy unless overridden
info = app.ema_4h_periods_info(); check('4h periods default to strategy EMA 2/4', (info['fast'], info['slow']) == (2, 4))
app.EMA_4H_FAST, app.EMA_4H_SLOW = 9, 21
info = app.ema_4h_periods_info(); check('4h periods can be overridden (9/21)', (info['fast'], info['slow']) == (9, 21))
app.EMA_4H_FAST, app.EMA_4H_SLOW = 30, 10
info = app.ema_4h_periods_info(); check('invalid override (fast>=slow) falls back to 2/4', (info['fast'], info['slow']) == (2, 4))

print('\nALL PASS' if not FAIL else f'\n{len(FAIL)} FAILED: {FAIL}')
sys.exit(1 if FAIL else 0)
