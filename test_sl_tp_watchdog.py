"""Regression tests for exchange SL+TP watchdog and 30m-only position lock."""
import os, sys, tempfile
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(),'tpwd.db'), PAPER_START_BALANCE='1000',
                  BYBIT_API_KEY='k', BYBIT_API_SECRET='s', EXCHANGE='bybit',
                  SL_WATCHDOG_GRACE='0', STOP_LOSS_PCT='2')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app, live_exchanges as lx
app.init_db()

class Ex:
    REQUESTED=True; LiveError=lx.LiveError; MAX_POSITIONS=5; MAX_LEVERAGE=20; MARGIN=5; EXCHANGE='bybit'
    def __init__(self, items): self.items=items; self.stops=[]; self.tps=[]; self.closed=[]
    def positions(self,force=False): return {'ok':True,'items':self.items}
    def is_opening(self,s): return False
    def attach_stop(self,sym,side,sl):
        self.stops.append((sym,side,sl))
        next(x for x in self.items if x['symbol']==sym)['sl']=sl
    def attach_take_profit(self,sym,side,tp):
        self.tps.append((sym,side,tp))
        next(x for x in self.items if x['symbol']==sym)['tp']=tp
        return {'ok':True,'tp':tp}
    def close_position(self,sym,side,price):
        self.closed.append((sym,side))
        self.items[:]=[x for x in self.items if x['symbol']!=sym]
    def blocked_reason(self): return None

def item(sym='SOL_USDT', side='LONG', entry=100, mark=100, sl=98, tp=None):
    return {'symbol':sym,'side':side,'entry':entry,'mark':mark,'qty':1,'leverage':10,'margin':10,'sl':sl,'tp':tp}
def reset(ex):
    app.live_exchanges=ex; app.SL_WATCHDOG=True; app.SL_WATCHDOG_GRACE=0
    app.ADOPT_EXCHANGE_POSITIONS=False; app._wd_first_seen.clear(); app._wd_fails.clear()
    with app.db() as c: c.execute('DELETE FROM positions')
    app.apply_settings({'tp_rr':1.5,'tp_multiplier':1.0})

# SL exists, TP missing -> attach TP at 1.5R, never rewrite SL.
ex=Ex([item()]); reset(ex); app.sl_watchdog_once()
assert not ex.stops and len(ex.tps)==1 and abs(ex.tps[0][2]-103.0)<1e-8
assert ex.items[0]['sl']==98 and ex.items[0]['tp']==103
# Both missing -> attach SL then TP.
ex=Ex([item(sym='ETH_USDT',entry=200,mark=200,sl=None)]); reset(ex); app.sl_watchdog_once()
assert len(ex.stops)==1 and len(ex.tps)==1 and ex.tps[0][2]>200
# Existing TP -> no duplicate TP.
ex=Ex([item(sym='BTC_USDT',entry=50000,mark=50000,sl=49000,tp=51500)]); reset(ex); app.sl_watchdog_once()
assert not ex.tps
# MTF exit checks only 30m; 15m cannot close.
ex=Ex([item(sym='XRP_USDT',entry=100,mark=101,sl=98,tp=103)]); reset(ex)
app.ADOPT_EXCHANGE_POSITIONS=True
app.adopt_exchange_position(ex.items[0])
calls=[]
app.one_hour_opposite_warning=lambda *a:False
app.ema_timeframe_exit_confirmed=lambda sym,side,tf,opened=None: calls.append(tf) or (tf=='Min15')
app.manage_mtf_exits({'XRP_USDT':101})
assert calls==['Min30']
assert not ex.closed
# Fixed price TP is active even when the selected EMA exit mode is reverse/cross mode.
app.live_exchanges.REQUESTED=False
app.apply_settings({'exit_mode':'reverse','tp_rr':1.5,'tp_multiplier':1.0})
app.CURRENT_STRAT.update(app.get_strategy())
app.paper_open('ADA_USDT','LONG',100.0,'test entry',margin=10,leverage=5)
app.check_risk({'ADA_USDT':103.0})
with app.db() as c:
    assert c.execute("SELECT 1 FROM positions WHERE symbol='ADA_USDT'").fetchone() is None
print('ALL PASS: TP watchdog repairs missing TP, preserves SL, no duplicate TP, 15m is HOLD-only, and fixed TP works in reverse mode.')
