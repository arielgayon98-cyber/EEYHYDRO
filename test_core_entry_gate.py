"""Regression tests: confirmed 5m EMA2/EMA4 cross; no 1m/3m/1h entry filters. The only trend filter is the closed 4h EMA state."""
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
def htf(sym, interval):                      # 4h is the ONLY higher timeframe entry may read
    assert interval == 'Hour4', interval
    return [{'time': i * 14400, 'close': 100.0 + i * (1 if htf.up else -1)} for i in range(30)]
app.fetch_confirmed_htf = htf
for side in ('LONG', 'SHORT'):
    htf.up = side == 'LONG'                  # 4h agrees with the side being tested
    ok, note = app.mtf_trend_check('X_USDT', side)
    assert ok, note
    assert 'no 1m/3m/1h entry filter' in note, note
    path, note = app.entry_path('X_USDT', side)
    assert path == '5m_cross', (path, note)
    ok, note = app.evaluate_filters('X_USDT', side, [{'time': 0}], 1.0, 0.9, 100.0)
    assert ok, note
    assert '5m EMA2/4 confirmed crossover' in note and '4h EMA2/4' in note, note
print('PASS: 5m EMA2/4 crossover trigger; no 1m/3m/1h filter; 4h EMA is the only trend gate')
