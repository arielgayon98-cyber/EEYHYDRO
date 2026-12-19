"""Regression tests for the EMA-only entry cascade (Wyckoff is NOT part of entry)."""
import os, sys, tempfile, math
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), 'core.db'), PAPER_START_BALANCE='1000')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
app.CURRENT_STRAT.update(fast=2, slow=6)

def candles(up=True, n=100, start=100):
    out=[]; p=start
    for i in range(n):
        q=p+(0.5 if up else -0.5)+0.15*math.sin(i)
        out.append({'time':i*60,'open':p,'high':max(p,q)+.1,'low':min(p,q)-.1,'close':q,'vol':2})
        p=q
    return out

DATA={'Min60':candles(True), 'Min5':candles(True), 'Min3':candles(True)}
app.fetch_closed_candles=lambda sym,tf,n,as_of=None: DATA[tf]
# Wyckoff must have no influence: make it fail hard and the entry must still pass.
def boom(*a, **k): raise AssertionError('Wyckoff must not be consulted for entry')
app.wyckoff_confirm=boom; app.wyckoff_levels=boom; app._get_armed_setup=boom
ok,note=app.mtf_trend_check('X_USDT','LONG')
assert ok, note
assert 'Wyckoff' not in note, note
assert app.SL_MODE == 'atr'

DATA['Min3']=candles(False, start=150)
ok,note=app.mtf_trend_check('X_USDT','LONG')
assert not ok and '3m EMA2/6 is not aligned' in note, note
DATA['Min3']=candles(True); DATA['Min5']=candles(False, start=150)
ok,note=app.mtf_trend_check('X_USDT','LONG')
assert not ok and '5m EMA2/6 is not aligned' in note, note
DATA['Min5']=candles(True); DATA['Min60']=candles(False, start=150)
ok,note=app.mtf_trend_check('X_USDT','LONG')
assert not ok and '1h EMA2/6 is not aligned' in note, note
print('PASS EMA-only 1h/5m/3m cascade; Wyckoff not consulted')
