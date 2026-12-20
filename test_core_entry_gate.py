"""Regression tests: pure confirmed 5m EMA2/EMA4 cross; no 1m/3m/1h entry filters."""
import os, sys, tempfile
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), 'core.db'), PAPER_START_BALANCE='1000')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
app.CURRENT_STRAT.update(fast=2, slow=4)
assert app.get_strategy()['exit_mode'] == 'reverse', app.get_strategy()
# If any higher/lower timeframe data is requested, fail the test.
def boom(*a, **k): raise AssertionError('Entry must not consult 1m, 3m or 1h data')
app.fetch_closed_candles = boom
app.fetch_live_1h_candles = boom
app.fetch_candles = boom
for side in ('LONG', 'SHORT'):
    ok, note = app.mtf_trend_check('X_USDT', side)
    assert ok, note
    assert 'no 1m/3m/1h entry filter' in note, note
    path, note = app.entry_path('X_USDT', side)
    assert path == '5m_cross', (path, note)
    ok, note = app.evaluate_filters('X_USDT', side, [{'time': 0}], 1.0, 0.9, 100.0)
    assert ok, note
    assert 'PURE 5m' in note, note
print('PASS: pure 5m EMA2/4 crossover is the sole market-direction entry trigger; no 1m/3m/1h filter')
