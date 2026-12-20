import os, tempfile, sys
os.environ['DB_PATH'] = os.path.join(tempfile.mkdtemp(), 'pure5m.db')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
assert (app.get_strategy()['fast'], app.get_strategy()['slow']) == (2, 4)
assert app.setup_tf() == 'Min5'
assert app.exit_tf() == 'Min15'
assert app.EXIT_FALLBACK_TF == 'Min30'
assert app.DEFAULT_EXIT_MODE == 'reverse'
# Entry permission is independent of 1m/3m/1h bias and always accepts a valid caller-confirmed 5m cross.
for side in ('LONG', 'SHORT'):
    ok, note = app.mtf_trend_check('BTC_USDT', side)
    assert ok and 'no 1m/3m/1h entry filter' in note
print('PASS: EMA 2/4 defaults, fixed 5m entry, 15m primary/30m fallback exit, no direction filters')
