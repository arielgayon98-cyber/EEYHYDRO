"""4H trend meter endpoint: split follows the live 4h EMA spread; buy/sell permission follows the CLOSED 4h trend. Offline."""
import os, sys, tempfile, time
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), 'm.db'), PAPER_START_BALANCE='1000')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
FAIL = []
def check(n, c):
    print(('PASS  ' if c else 'FAIL  ') + n)
    if not c: FAIL.append(n)
def klines(fn, last_bump=0.0):
    def f(symbol, interval=None, start=None, end=None, priority=False):
        sec = 14400; n = 60; t0 = (int(time.time()) // sec) * sec - (n - 1) * sec
        out = {k: [] for k in ('time', 'open', 'close', 'high', 'low', 'vol', 'amount')}
        for i in range(n):
            c = fn(i) + (last_bump if i == n - 1 else 0)
            for k, v in (('time', t0 + i * sec), ('open', c), ('close', c), ('high', c), ('low', c), ('vol', 1), ('amount', 1)): out[k].append(v)
        return out
    return f
app.fetch_klines = klines(lambda i: 100 + i * 0.5)
d = app.compute_trend4h('X_USDT')
check('uptrend: green side dominates', d['green_pct'] > 60 and d['red_pct'] == 100 - d['green_pct'])
check('uptrend: BUY allowed, SELL blocked', d['buy_allowed'] and not d['sell_allowed'] and d['closed']['trend'] == 'BULLISH')
app.fetch_klines = klines(lambda i: 200 - i * 0.5)
d = app.compute_trend4h('X_USDT')
check('downtrend: red side dominates', d['red_pct'] > 60)
check('downtrend: SELL allowed, BUY blocked', d['sell_allowed'] and not d['buy_allowed'] and d['closed']['trend'] == 'BEARISH')
app.fetch_klines = klines(lambda i: 100.0)
d = app.compute_trend4h('X_USDT')
check('flat: 50% / 50%', d['green_pct'] == 50)
app.fetch_klines = klines(lambda i: 200 - i * 0.5, last_bump=8.0)
d = app.compute_trend4h('X_USDT')
check('bearish closed but live candle bouncing: meter moves toward green, filter still bearish',
      d['closed']['trend'] == 'BEARISH' and d['live']['trend'] == 'BULLISH' and d['green_pct'] > 50 and not d['buy_allowed'])
app.fetch_klines = lambda *a, **k: {'time': [1], 'open': [1], 'close': [1], 'high': [1], 'low': [1], 'vol': [1], 'amount': [1]}
try: app.compute_trend4h('X_USDT'); check('not enough data raises', False)
except Exception: check('not enough data raises', True)
r = app.api_trend4h('BTC_USDT'); check('api returns an error payload (no data), not a crash', hasattr(r, 'status_code') and r.status_code == 503)
print('\nALL PASS' if not FAIL else f'\n{len(FAIL)} FAILED: {FAIL}')
sys.exit(1 if FAIL else 0)
