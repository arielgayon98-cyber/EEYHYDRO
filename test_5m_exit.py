"""Strategy contract: 5m EMA2/4 is entry-only; 15m primary / 30m fallback are TP exits."""
import os, sys, tempfile
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), 'x5.db'), PAPER_START_BALANCE='1000', LIVE_TRADING='false', EXIT_5M_CROSS='false', EMA_4H_FILTER='true')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app
app.init_db()
app.CURRENT_STRAT.update(app.get_strategy()); app.CURRENT_TF.update(key='Min5', label='5m')
FAIL=[]
def check(name, cond):
    print(('PASS  ' if cond else 'FAIL  ') + name)
    if not cond: FAIL.append(name)
def pos(sym):
    with app.db() as c: r=c.execute('SELECT side FROM positions WHERE symbol=?',(sym,)).fetchone()
    return r['side'] if r else None
def reason(sym):
    with app.db() as c: r=c.execute("SELECT reason FROM trades WHERE symbol=? AND action='CLOSE' ORDER BY id DESC LIMIT 1",(sym,)).fetchone()
    return r['reason'] if r else ''
def fire(sym, side, t, price):
    app.handle_signal(sym, side, [{'time':t,'close':price,'vol':1.0}], 1.0, 0.9, 1.0, price)

check('5m exit disabled by default', app.EXIT_5M_CROSS is False)
check('4h major-trend entry filter remains enabled', app.EMA_4H_FILTER is True)

# An opposite 5m entry signal cannot close an existing position.
app.paper_open('AAA_USDT','LONG',100.0,'test')
fire('AAA_USDT','SHORT',1000,101.0)
check('opposite 5m cross does not close LONG',pos('AAA_USDT')=='LONG' and not reason('AAA_USDT'))

# 15m primary wins immediately and 30m is not queried after it.
app.one_hour_opposite_warning=lambda *a:False
seen=[]
app.ema_timeframe_exit_confirmed=lambda sym,side,tf,opened=None:(seen.append(tf),tf=='Min15')[1]
app.manage_mtf_exits({'AAA_USDT':102.0})
check('15m primary closes position',pos('AAA_USDT') is None and '15m primary' in reason('AAA_USDT'))
check('15m checked before 30m fallback',seen==['Min15'])

# 30m fallback is used when 15m has no confirmed cross.
app.paper_open('BBB_USDT','SHORT',100.0,'test')
seen=[]
app.ema_timeframe_exit_confirmed=lambda sym,side,tf,opened=None:(seen.append(tf),tf=='Min30')[1]
app.manage_mtf_exits({'BBB_USDT':98.0})
check('30m fallback closes when 15m is quiet',pos('BBB_USDT') is None and '30m fallback' in reason('BBB_USDT'))
check('both exit timeframes checked in order',seen==['Min15','Min30'])

print('\nALL PASS' if not FAIL else f'\n{len(FAIL)} FAILED: {FAIL}')
sys.exit(1 if FAIL else 0)
