"""Offline test of the live adapter (Bybit / Bitget paths) with a fake CCXT client. No network, no real orders."""
import os, types
os.environ.update(LIVE_TRADING='true', DASHBOARD_PASSWORD='x', BYBIT_API_KEY='k', BYBIT_API_SECRET='s',
                  BITGET_API_KEY='k', BITGET_API_SECRET='s', BITGET_API_PASSPHRASE='p', LIVE_MARGIN_USDT='5', LIVE_MAX_LEVERAGE='10')
import live_exchanges as lx

class Fake:
    def __init__(self, stop_fails=False, benign=False, protection_missing=False, tp_fails=False):
        self.calls=[]; self.free=100.0; self.side='long'; self.stop_fails=stop_fails; self.benign=benign
        self.protection_missing=protection_missing; self.tp_fails=tp_fails; self.pos=False
        self.markets={'BTC/USDT:USDT':{'id':'BTCUSDT','base':'BTC','quote':'USDT','settle':'USDT','swap':True,'linear':True,'active':True,
                      'contractSize':1,'limits':{'amount':{'min':0.001},'cost':{'min':5}}}}
        self.opened=[]
    def load_markets(self): return self.markets
    def set_margin_mode(self,m,sym,params=None):
        self.calls.append(('margin',m,params))
        if self.benign: raise Exception('retCode 110026 margin mode not modified')
    def set_leverage(self,l,sym):
        self.calls.append(('lev',l))
        if self.benign: raise Exception('leverage not modified (110043)')
    def fetch_ticker(self,s): return {'last':50000.0}
    def amount_to_precision(self,s,a): return f'{a:.3f}'
    def price_to_precision(self,s,p): return f'{p:.1f}'
    def fetch_balance(self): return {'free':{'USDT':self.free},'total':{'USDT':self.free}}
    def fetch_positions(self,syms=None,params=None):
        return [{'symbol':'BTC/USDT:USDT','contracts':0.005,'side':self.side,'initialMargin':25.0,
                 'info':getattr(self,'protection',{})}] if self.pos else []
    def fetch_position_mode(self,symbol): return {'hedged':False}
    def privateGetV5PositionList(self,params):
        self.calls.append(('position_mode',params))
        return {'result':{'list':[{'positionIdx':0,'symbol':params['symbol']}]}}
    def create_order(self,sym,typ,side,amount,price=None,params=None):
        params=params or {}; self.calls.append(('order',typ,side,amount,params))
        if 'stopLossPrice' in params:
            if self.stop_fails: raise Exception('stop rejected')
            self.opened.append({'id':'stop1','stopPrice':params['stopLossPrice'],'side':side,'reduceOnly':True,'info':{'reduceOnly':True}})
            return {'id':'stop1'}
        if 'takeProfitPrice' in params:
            if self.tp_fails: raise Exception('TP rejected')
            self.opened.append({'id':'tp1','stopPrice':params['takeProfitPrice'],'side':side,'reduceOnly':True,'info':{'reduceOnly':True}})
            return {'id':'tp1'}
        if params.get('reduceOnly'): self.pos=False; return {'id':'close1','average':50000.0}
        self.pos=True; self.side='long' if side=='buy' else 'short'; return {'id':'e1','status':'closed','filled':amount,'average':50000.0}
    def privatePostV5PositionTradingStop(self,req):
        self.calls.append(('tradingstop',req)); self.ts=req
        self.protection={} if self.protection_missing else {'stopLoss':req.get('stopLoss'),'takeProfit':req.get('takeProfit')}
    def fetch_order(self,i,s): return {'id':i,'status':'closed','filled':0.005,'average':50000.0}
    def fetch_open_orders(self,sym,a=None,b=None,params=None):
        params=params or {}
        return list(self.opened) + ([{'id':'old-stop','stopPrice':49000.0,'side':'sell','reduceOnly':True}] if params.get('stop') else [])
    def cancel_order(self,i,s,params=None): self.calls.append(('cancel',i,params))
    def close(self): pass

def run(exchange, **kw):
    lx.EXCHANGE=exchange; f=Fake(**kw); lx._client=lambda: f; return f

for ex in ('bybit','bitget'):
    f=run(ex)
    qty,avg,margin=lx.open_position('BTC_USDT','LONG',50000,5,10,49000.0,51500.0)
    details=lx.protection_details('BTC_USDT')
    assert details.get('sl_verified') is True and details.get('tp_verified') is True, details
    orders=[c for c in f.calls if c[0]=='order']
    assert orders[0][2]=='buy' and orders[0][4].get('clientOrderId'), orders[0]
    if ex=='bitget': assert orders[0][4]['marginMode']=='isolated'
    if ex=='bybit':
        ts=[c for c in f.calls if c[0]=='tradingstop'][0][1]; assert ts['stopLoss']=='49000.0' and ts['takeProfit']=='51500.0' and ts['category']=='linear', ts
        assert not any('stopLossPrice' in o[4] for o in orders)
    else:
        stop=orders[1]; assert stop[2]=='sell' and stop[4]['stopLossPrice']==49000.0 and stop[4]['reduceOnly'], stop
        assert any(o[4].get('takeProfitPrice')==51500.0 for o in orders), 'TP missing'
    mm=[c for c in f.calls if c[0]=='margin'][0]
    assert (mm[2]=={'leverage':10}) == (ex=='bybit'), mm
    assert abs(qty-0.005)<1e-9 and avg==50000.0
    lx.close_position('BTC_USDT','LONG',50000)
    assert ('cancel','old-stop',{'stop':True}) in f.calls, 'stale conditional stop must be cancelled on close'
    print(ex,'open+stop+close OK')

f=run('bybit',benign=True); lx.open_position('BTC_USDT','SHORT',50000,5,10,51000.0)
assert [c for c in f.calls if c[0]=='order'][0][2]=='sell' and any(c[0]=='tradingstop' for c in f.calls); print('already-set margin/leverage tolerated OK')

f=run('bitget',stop_fails=True)
try: lx.open_position('BTC_USDT','LONG',50000,5,10,49000.0); raise SystemExit('should have failed closed')
except lx.LiveError as e: assert 'emergency close confirmed' in str(e), e
assert f.pos is False; print('stop rejected -> position flattened, no bot record OK')

try: run('bybit'); lx.open_position('BTC_USDT','LONG',50000,0.1,1,49000.0); raise SystemExit('min notional not enforced')
except lx.LiveError as e: assert 'minimum' in str(e); print('min notional guard OK')
f=run('bybit'); f.pos=True; f.side='long'
try: lx.open_position('BTC_USDT','LONG',50000,5,10,49000.0); raise SystemExit('cap not enforced')
except lx.LiveError as e: assert 'already has 1 open' in str(e); print('exchange-wide position cap (orphans counted) OK')
f=run('bybit'); f.free=1.52
try: lx.open_position('BTC_USDT','LONG',50000,5,10,49000.0)
except lx.LiveError as e: assert 'minimum' in str(e); print('margin capped to free balance OK')
print('ALL LIVE ADAPTER TESTS PASSED')

f=run('bybit',protection_missing=True)
try: lx.open_position('BTC_USDT','LONG',50000,5,10,49000.0,51500.0); raise SystemExit('unverified Bybit protection must fail closed')
except lx.LiveError as e: assert 'did not confirm' in str(e), e
assert f.pos is False, 'unprotected Bybit position must be emergency closed'
print('Bybit unverified SL/TP -> emergency close OK')

f=run('bitget',tp_fails=True)
try: lx.open_position('BTC_USDT','LONG',50000,5,10,49000.0,51500.0); raise SystemExit('rejected Bitget TP must fail closed')
except lx.LiveError as e: assert 'TP rejected' in str(e), e
assert f.pos is False, 'position must be emergency closed if TP rejected'
print('Bitget TP rejected -> emergency close OK')

# Bybit position mode is read from V5 positionIdx (0 = one-way).
f=run('bybit'); assert lx._position_mode(f, 'BTC/USDT:USDT', f.markets['BTC/USDT:USDT']) == 'one-way'
f.privateGetV5PositionList=lambda params: {'result':{'list':[{'positionIdx':1},{'positionIdx':2}]}}
assert lx._position_mode(f, 'BTC/USDT:USDT', f.markets['BTC/USDT:USDT']) == 'hedge'
print('Bybit V5 positionIdx mode detection OK')


# ---------------------------------------------------------------- V18 additions
# TP on the wrong side of the real fill must fail closed (never silently dropped, never tp_verified True).
for ex in ('bybit','bitget'):
    f=run(ex)
    try: lx.open_position('BTC_USDT','LONG',50000,5,10,49000.0,49500.0); raise SystemExit('wrong-side TP must fail closed')
    except lx.LiveError as e: assert 'wrong side' in str(e), e
    assert f.pos is False, 'position must be emergency closed on invalid TP'
print('wrong-side TP -> emergency close OK')

# tp=None is STRATEGY-MANAGED: no exchange TP is placed and tp_verified is None, not True.
for ex in ('bybit','bitget'):
    f=run(ex); lx.open_position('BTC_USDT','LONG',50000,5,10,49000.0,None)
    d=lx.protection_details('BTC_USDT')
    assert d['sl_verified'] is True and d['tp_verified'] is None and d['tp_mode']=='STRATEGY-MANAGED', d
    if ex=='bybit': assert 'takeProfit' not in [c for c in f.calls if c[0]=='tradingstop'][0][1]
    else: assert not any(c[0]=='order' and 'takeProfitPrice' in c[4] for c in f.calls)
    lx.close_position('BTC_USDT','LONG',50000)
print('TP MODE STRATEGY-MANAGED (tp_verified None) OK')

# Bitget strict read-back: unrelated reduce-only order at the same price must NOT verify.
class Impostor(Fake):
    def create_order(self,sym,typ,side,amount,price=None,params=None):
        r=super().create_order(sym,typ,side,amount,price,params)
        if params and 'stopLossPrice' in params:
            self.opened.clear()   # real stop is not visible ...
            self.opened.append({'id':'someone-else','stopPrice':params['stopLossPrice'],'side':side,'reduceOnly':True,'info':{'reduceOnly':True}})
        return r
lx.EXCHANGE='bitget'; f=Impostor(); lx._client=lambda: f
try: lx.open_position('BTC_USDT','LONG',50000,5,10,49000.0,51500.0); raise SystemExit('impostor order verified')
except lx.LiveError as e: assert 'read-back' in str(e) or 'emergency' in str(e), e
assert f.pos is False
# wrong closing side at the right id/price must not verify either
class WrongSide(Fake):
    def create_order(self,sym,typ,side,amount,price=None,params=None):
        r=super().create_order(sym,typ,side,amount,price,params)
        for o in self.opened: o['side']='buy' if o.get('side')=='sell' else o.get('side')
        return r
f=WrongSide(); lx._client=lambda: f
try: lx.open_position('BTC_USDT','LONG',50000,5,10,49000.0,51500.0); raise SystemExit('wrong side verified')
except lx.LiveError: pass
assert f.pos is False
print('Bitget strict read-back (id + price + reduceOnly + side) OK')

# Bybit tick-size tolerance: exchange value one tick off is accepted, 3 ticks off is not.
class Tick(Fake):
    def __init__(self,off,**kw):
        super().__init__(**kw); self.off=off
        self.markets['BTC/USDT:USDT']['info']={'priceFilter':{'tickSize':'0.5'}}
    def privatePostV5PositionTradingStop(self,req):
        self.calls.append(('tradingstop',req))
        self.protection={'stopLoss':str(float(req['stopLoss'])+self.off),'takeProfit':req['takeProfit']}
lx.EXCHANGE='bybit'; f=Tick(0.5); lx._client=lambda: f
lx.open_position('BTC_USDT','LONG',50000,5,10,49000.0,51500.0); lx.close_position('BTC_USDT','LONG',50000)
f=Tick(1.5); lx._client=lambda: f
try: lx.open_position('BTC_USDT','LONG',50000,5,10,49000.0,51500.0); raise SystemExit('3-tick deviation accepted')
except lx.LiveError: pass
print('Bybit tick-size tolerance OK')

# Entry-block latch: protection fails AND emergency close fails -> entries stay blocked until reconciled flat.
class NoClose(Fake):
    def create_order(self,sym,typ,side,amount,price=None,params=None):
        if params and params.get('reduceOnly') and 'stopLossPrice' not in params and 'takeProfitPrice' not in params and self.pos and self.stop_fails:
            raise Exception('close rejected')
        return super().create_order(sym,typ,side,amount,price,params)
lx.clear_protection_failed(); assert 'PROTECTION_FAILED' not in str(lx.blocked_reason())
lx.EXCHANGE='bitget'; f=NoClose(stop_fails=True); lx._client=lambda: f
try: lx.open_position('BTC_USDT','LONG',50000,5,10,49000.0,51500.0); raise SystemExit('should raise')
except lx.LiveError as e: assert 'CRITICAL' in str(e) and 'NOT confirmed' in str(e), e
assert 'PROTECTION_FAILED' in lx.blocked_reason() and 'BTC_USDT' in lx.protection_failed_symbols()
f2=Fake(); lx._client=lambda: f2
try: lx.open_position('ETH_USDT','LONG',50000,5,10,49000.0); raise SystemExit('latch must block all entries')
except lx.LiveError as e: assert 'PROTECTION_FAILED' in str(e), e
assert not [c for c in f2.calls if c[0]=='order'], 'no order may be sent while latched'
f.stop_fails=False; f.pos=True; lx._client=lambda: f
lx.close_position('BTC_USDT','LONG',50000)          # exchange-confirmed flat releases the latch
assert not lx.protection_failed_symbols() and 'PROTECTION_FAILED' not in str(lx.blocked_reason())
print('process-level PROTECTION_FAILED entry latch OK')

# Enriched positions() payload.
class PosFake(Fake):
    def fetch_positions(self,syms=None,params=None):
        return [{'symbol':'ETH/USDT:USDT','contracts':2,'contractSize':1,'side':'long','entryPrice':3000,'markPrice':3010,
                 'initialMargin':300,'leverage':5,'stopLossPrice':2900,'marginMode':'isolated','info':{'positionIdx':0}},
                {'symbol':'BTC/USDT:USDT','contracts':1,'contractSize':1,'side':'short','entryPrice':50000,'info':{'tradeMode':'0'}}]
lx.EXCHANGE='bybit'; lx._POS_CACHE.update(t=0.0,v=None); lx._client=lambda: PosFake()
items={i['symbol']:i for i in lx.positions()['items']}
e,b=items['ETH_USDT'],items['BTC_USDT']
assert (e['margin_mode'],e['protection_status'],e['tp_mode'])==('isolated','PROTECTED','STRATEGY-MANAGED'), e
assert (b['margin_mode'],b['protection_status'])==('cross','UNPROTECTED'), b
print('enriched positions payload OK')
print('ALL V18 TESTS PASSED')

# ---------------------------------------------------------------- HyroTrader (Bybit DEMO) additions
import tempfile, json, importlib.util
_tmp = tempfile.mkdtemp(); os.environ['DB_PATH'] = os.path.join(_tmp, 'paper.db')
os.environ.update(HYROTRADER_API_KEY='hk', HYROTRADER_API_SECRET='hs', HYRO_INITIAL_BALANCE='10000')
for k in ('HYRO_MAX_LOSS_PCT','HYRO_DAILY_DD_BLOCK_PCT','HYRO_MAX_DD_BLOCK_PCT'): os.environ.pop(k, None)

# 1) real ccxt client points at the Bybit DEMO host; credentials come from HYROTRADER_* env vars
spec = importlib.util.spec_from_file_location('lx_real', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'live_exchanges.py'))
real = importlib.util.module_from_spec(spec); spec.loader.exec_module(real); real.EXCHANGE = 'hyrotrader'
c = real._client(); assert 'api-demo' in c.urls['api']['private'] and 'api-demo' in c.urls['api']['public'], c.urls['api']
assert c.apiKey == 'hk' and c.secret == 'hs'
assert real._bybit_family() and real.blocked_reason() is None, real.blocked_reason()
os.environ['HYRO_INITIAL_BALANCE'] = '0'; assert 'HYRO_INITIAL_BALANCE' in real.blocked_reason(); os.environ['HYRO_INITIAL_BALANCE'] = '10000'
print('Hyro: demo host + env credentials + required account size OK')

# 2) credentials pasted in the app (encrypted) are used when env vars are absent
from cryptography.fernet import Fernet; import universal_exchanges as ux
os.environ['EXCHANGE_ENCRYPTION_KEY'] = Fernet.generate_key().decode()
ux.add_account(os.environ['DB_PATH'], 'hyrotrader', 'My Hyro', 'PASTEDKEY', 'PASTEDSECRET')
saved_env = {k: os.environ.pop(k) for k in ('HYROTRADER_API_KEY', 'HYROTRADER_API_SECRET')}
real.ACCOUNT_DB_PATH = os.environ['DB_PATH']; real._SAVED_CACHE.update(t=0.0, v=None)
assert real._credentials('hyrotrader') == ('PASTEDKEY', 'PASTEDSECRET', ''), real._credentials('hyrotrader')
os.environ.update(saved_env)
print('Hyro: API pasted in app (encrypted) is used by live execution OK')

# 3) full entry on the Bybit-family path (native trading-stop), 4) per-trade cap, 5) drawdown guards
class HFake(Fake):
    def __init__(self, **kw):
        super().__init__(**kw); self.free = 10000.0       # equity equals the 10k Hyro account
        self.markets['BTC/USDT:USDT']['limits'] = {'amount': {'min': 0.0001}, 'cost': {'min': 1}}
    def amount_to_precision(self, s, a): return f'{a:.5f}'

lx.EXCHANGE = 'hyrotrader'; f = HFake(); lx._client = lambda: f
assert lx.blocked_reason() is None, lx.blocked_reason()
lx.open_position('BTC_USDT', 'LONG', 50000, 5, 10, 49000.0, 51500.0)
assert any(c[0] == 'tradingstop' for c in f.calls) and lx.protection_details('BTC_USDT')['protection_mode'] == 'position-level'
amt = [c for c in f.calls if c[0] == 'order'][0][3]; assert abs(float(amt) - 0.001) < 1e-9, amt   # 10000 acct: no cap needed
print('Hyro: entry with native position-level SL/TP OK')

os.environ['HYRO_INITIAL_BALANCE'] = '40'; f = HFake(); lx._client = lambda: f
lx.open_position('BTC_USDT', 'LONG', 50000, 5, 10, 49000.0, 51500.0)
amt = float([c for c in f.calls if c[0] == 'order'][0][3]); assert 0 < amt < 0.001, amt
assert amt * 1000 <= 40 * 0.02 + 1e-9, amt                                    # stop-out loss stays under the per-trade cap
os.environ['HYRO_INITIAL_BALANCE'] = '10'; f = Fake(); lx._client = lambda: f   # reduced size below exchange minimum
try: lx.open_position('BTC_USDT', 'LONG', 50000, 5, 10, 49000.0, 51500.0); raise SystemExit('cap must refuse')
except lx.LiveError as e: assert 'HYRO GUARD' in str(e), e
assert not [c for c in f.calls if c[0] == 'order'], 'no order may be sent when the cap cannot be met'
print('Hyro: 3% max-loss-per-trade cap (size reduced / refused) OK')

os.environ['HYRO_INITIAL_BALANCE'] = '10000'
f = HFake(); f.free = 10000.0; lx._client = lambda: f
lx.open_position('BTC_USDT', 'LONG', 50000, 5, 10, 49000.0, 51500.0)          # sets today's baseline at 10000
f = HFake(); f.free = 9500.0; lx._client = lambda: f                           # -5% on the day (block at 4%)
try: lx.open_position('BTC_USDT', 'LONG', 50000, 5, 10, 49000.0, 51500.0); raise SystemExit('daily guard')
except lx.LiveError as e: assert 'today' in str(e), e
os.remove(os.path.join(_tmp, 'hyro_state.json'))
f = HFake(); f.free = 9000.0; lx._client = lambda: f                           # -10% from the initial balance (block at 8%)
try: lx.open_position('BTC_USDT', 'LONG', 50000, 5, 10, 49000.0, 51500.0); raise SystemExit('max dd guard')
except lx.LiveError as e: assert 'below the initial' in str(e), e
assert not [c for c in f.calls if c[0] == 'order']
print('Hyro: daily (4%) and max (8%) drawdown entry guards OK')
print('ALL HYRO TESTS PASSED')
