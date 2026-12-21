"""1m SMC reversal exception: sweep -> CHoCH -> 1m EMA2/4 cross lets a counter-4h entry through. Offline."""
import os, sys, tempfile, time
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), 'r1.db'), PAPER_START_BALANCE='1000')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
FAIL = []
def check(n, c):
    print(('PASS  ' if c else 'FAIL  ') + n)
    if not c: FAIL.append(n)

def mk(closes, wick=0.3):
    return [{'time': i * 60, 'open': c, 'close': c, 'high': c + wick, 'low': c - wick, 'vol': 1.0} for i, c in enumerate(closes)]
def mirror(cs):   # price -> 200 - price (turns a bullish pattern into a bearish one)
    return [{**c, 'open': 200 - c['open'], 'close': 200 - c['close'], 'high': 200 - c['low'], 'low': 200 - c['high']} for c in cs]

# prior downtrend with small zig-zags (creates lower-high pivots), liquidity sweep, then a bounce through the last lower high
down = [100 - 0.25 * i + (0.8 if i % 4 == 0 else 0.0) for i in range(70)]
sweep = [down[-1] - 2.5]                                  # sharp drop = swing low that sweeps the prior lows
bounce = [sweep[0] + 1.3 * k for k in range(1, 11)]       # strong rebound
good = mk(down + sweep + bounce)
ok, why = app.detect_1m_reversal(good, 'LONG', 2, 4)
check('bullish sweep -> CHoCH -> EMA2/4 cross is detected', ok)
print('      ', why)
ok, why = app.detect_1m_reversal(good, 'SHORT', 2, 4); check('same candles are not a bearish reversal', not ok)

no_bounce = mk(down + sweep + [sweep[0] + 0.05 * k for k in range(1, 11)])
ok, why = app.detect_1m_reversal(no_bounce, 'LONG', 2, 4); check('no CHoCH / cross yet: not a reversal', not ok and 'CHoCH' in why or 'reclaim' in why); print('      ', why)

weak = mk(down + sweep + [sweep[0] + min(0.9 * k, 3.0) for k in range(1, 11)])
ok, why = app.detect_1m_reversal(weak, 'LONG', 2, 4); check('reclaims the low but never breaks the lower-high (no CHoCH): not a reversal', (not ok) and ('CHoCH' in why or 'cross' in why)); print('      ', why)

no_sweep = mk(down + sweep + [sweep[0] + 0.4 * k for k in range(1, 11)])
ok, why = app.detect_1m_reversal(no_sweep, 'LONG', 2, 4); check('breakdown that never reclaims the swept low: not a reversal', not ok); print('      ', why)

stale = mk(down + sweep + bounce + [bounce[-1] + 0.2 * k for k in range(1, 25)])
ok, why = app.detect_1m_reversal(stale, 'LONG', 2, 4); check('old cross (> fresh limit): not a reversal', (not ok) and 'old' in why); print('      ', why)

faded = mk(down + sweep + bounce + [bounce[-1] - 3.0 * k for k in range(1, 3)])
ok, why = app.detect_1m_reversal(faded, 'LONG', 2, 4); check('cross faded again: not a reversal', (not ok) and 'no longer in force' in why); print('      ', why)

bear = mirror(good)
ok, why = app.detect_1m_reversal(bear, 'SHORT', 2, 4); check('mirror: bearish sweep -> CHoCH -> cross detected', ok); print('      ', why)
ok, why = app.detect_1m_reversal(bear, 'LONG', 2, 4); check('mirror is not a bullish reversal', not ok)
ok, why = app.detect_1m_reversal(good[:20], 'LONG', 2, 4); check('too few candles: no signal', not ok)

# wired into the optional 4h filter: this test explicitly enables that legacy option
app.EMA_4H_FILTER = True
def feed(data):
    def f(sym, interval):
        return data[interval] if isinstance(data, dict) else data
    return f
H4 = [{'time': i * 14400, 'close': 200.0 - i} for i in range(30)]
app.fetch_klines = lambda *a, **k: (_ for _ in ()).throw(RuntimeError('meter down'))      # meter reversal unavailable
app._trend4h_cache.clear()
app.fetch_confirmed_htf = feed({'Hour4': H4, 'Min1': good})
ok, n = app.ema_4h_check('Z_USDT', 'LONG'); check('4h bearish + 1m bullish reversal: BUY allowed', ok and '1m bullish reversal' in n); print('      ', n)
app.fetch_confirmed_htf = feed({'Hour4': H4, 'Min1': no_bounce})
ok, n = app.ema_4h_check('Z_USDT', 'LONG'); check('4h bearish, no 1m reversal: BUY blocked', not ok)
app.ONE_MIN_REVERSAL = False
app.fetch_confirmed_htf = feed({'Hour4': H4, 'Min1': good})
ok, n = app.ema_4h_check('Z_USDT', 'LONG'); check('ONE_MIN_REVERSAL=false: BUY blocked', not ok)
app.ONE_MIN_REVERSAL = True
H4UP = [{'time': i * 14400, 'close': 100.0 + i} for i in range(30)]
app.fetch_confirmed_htf = feed({'Hour4': H4UP, 'Min1': bear})
ok, n = app.ema_4h_check('Z_USDT', 'SHORT'); check('4h bullish + 1m bearish reversal: SELL allowed', ok)
app.fetch_confirmed_htf = feed({'Hour4': H4UP, 'Min1': good})
ok, n = app.ema_4h_check('Z_USDT', 'LONG'); check('with the 4h trend, 1m data is not even needed', ok)

print('\nALL PASS' if not FAIL else f'\n{len(FAIL)} FAILED: {FAIL}')
sys.exit(1 if FAIL else 0)
