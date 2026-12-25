"""Environment-driven CCXT live execution adapter for USDT linear perpetuals.

Only one exchange is selected per bot process via LIVE_EXCHANGE. Credentials are
read exclusively from environment variables. LIVE_TRADING defaults OFF.
The adapter fails closed if a protective exchange-side stop cannot be confirmed.
"""
import os, math, logging, time, threading
from datetime import datetime, timezone
from decimal import Decimal

log = logging.getLogger('live_exchanges')

EXCHANGES = {
    'mexc': 'mexc', 'bybit': 'bybit', 'binance': 'binanceusdm', 'okx': 'okx',
    'kucoin': 'kucoinfutures', 'bingx': 'bingx', 'bitget': 'bitget', 'gateio': 'gateio',
    # HyroTrader prop firm = Bybit DEMO trading (api-demo.bybit.com) with the API key generated for the Hyro account.
    'hyrotrader': 'bybit'
}

def _bool(name, default=False):
    return os.getenv(name, str(default)).strip().lower() in ('1','true','yes','on')
def _positive(name, default):
    try:
        v=float(os.getenv(name, str(default)))
        return v if math.isfinite(v) and v>0 else float(default)
    except Exception: return float(default)

REQUESTED = _bool('LIVE_TRADING', False)
EXCHANGE = os.getenv('LIVE_EXCHANGE', 'mexc').strip().lower()
MARGIN = _positive('LIVE_MARGIN_USDT', 5)
MAX_LEVERAGE = max(1, int(_positive('LIVE_MAX_LEVERAGE', 5)))
MAX_POSITIONS = max(1, int(_positive('LIVE_MAX_POSITIONS', 1)))
ACCOUNT_DB_PATH = None        # set by app.py: lets HyroTrader credentials be pasted in the app (encrypted) instead of env vars

def _nonneg(name, default):
    try:
        v = float(os.getenv(name, str(default)))
        return v if math.isfinite(v) and v >= 0 else float(default)
    except Exception: return float(default)

def _bybit_family(): return EXCHANGE in ('bybit', 'hyrotrader')
def _hyro(): return EXCHANGE == 'hyrotrader'

class LiveError(RuntimeError): pass

# V18: process-level entry-block latch. Set when a protective stop failed AND the
# emergency close could not be confirmed flat, i.e. a possibly UNPROTECTED position
# exists on the exchange. While any symbol is latched, blocked_reason() is non-empty
# and every automatic entry is refused until the position is reconciled flat
# (close_position/is_open confirm flat) or clear_protection_failed() is called.
_PROTECTION_FAILED_SYMBOLS = {}
_ENTRY_BLOCK_LOCK = threading.Lock()

def _latch_protection_failed(internal_symbol, side, detail):
    with _ENTRY_BLOCK_LOCK:
        _PROTECTION_FAILED_SYMBOLS[str(internal_symbol).upper()] = {
            'side': side, 'detail': str(detail)[:400], 'at': datetime.now(timezone.utc).isoformat()}
    log.critical('PROTECTION_FAILED latch set for %s %s: %s', internal_symbol, side, detail)

def clear_protection_failed(internal_symbol=None):
    """Release the latch for one symbol (or all) after the exchange position was reconciled flat."""
    with _ENTRY_BLOCK_LOCK:
        if internal_symbol is None: _PROTECTION_FAILED_SYMBOLS.clear()
        else: _PROTECTION_FAILED_SYMBOLS.pop(str(internal_symbol).upper(), None)

def protection_failed_symbols():
    with _ENTRY_BLOCK_LOCK:
        return {k: dict(v) for k, v in _PROTECTION_FAILED_SYMBOLS.items()}

# V19: symbols whose entry is in flight (fill -> SL attach). The SL watchdog must not touch these.
_OPENING = {}
_OPENING_LOCK = threading.Lock()
def _opening_add(internal_symbol):
    with _OPENING_LOCK: _OPENING[_base_symbol(internal_symbol)] = time.time()
def _opening_done(internal_symbol):
    with _OPENING_LOCK: _OPENING.pop(_base_symbol(internal_symbol), None)
def is_opening(internal_symbol, max_age=90):
    with _OPENING_LOCK:
        t = _OPENING.get(_base_symbol(internal_symbol))
    return t is not None and time.time() - t < max_age

# Per-process details from the last verified live entry; persisted by app.py immediately.
_PROTECTION_DETAILS = {}
def protection_details(internal_symbol):
    return dict(_PROTECTION_DETAILS.get(str(internal_symbol).upper(), {}))

def _credentials(exchange):
    pfx=exchange.upper()
    key=os.getenv(f'{pfx}_API_KEY','').strip()
    secret=os.getenv(f'{pfx}_API_SECRET','').strip()
    password=os.getenv(f'{pfx}_API_PASSPHRASE','').strip()
    if exchange == 'mexc':
        key=os.getenv('MEXC_API_KEY','').strip(); secret=os.getenv('MEXC_API_SECRET','').strip()
    if exchange == 'hyrotrader' and (not key or not secret) and ACCOUNT_DB_PATH:
        saved=_saved_hyro_credentials()
        if saved: key,secret,password=saved
    return key,secret,password

_SAVED_CACHE = {'t': 0.0, 'v': None}
def _saved_hyro_credentials():
    now=time.time()
    if now-_SAVED_CACHE['t']<10: return _SAVED_CACHE['v']
    try:
        import universal_exchanges
        v=universal_exchanges.get_credentials(ACCOUNT_DB_PATH,'hyrotrader')
    except Exception: v=None
    _SAVED_CACHE['t'],_SAVED_CACHE['v']=now,v
    return v

def blocked_reason():
    if not REQUESTED: return 'LIVE_TRADING is off'
    with _ENTRY_BLOCK_LOCK:
        failed = sorted(_PROTECTION_FAILED_SYMBOLS)
    if failed:
        return ('PROTECTION_FAILED: CRITICAL possibly UNPROTECTED live position on ' + EXCHANGE.upper() + ' for '
                + ', '.join(failed) + '; emergency close not confirmed. All automatic entries blocked until reconciled flat on the exchange')
    if EXCHANGE not in EXCHANGES: return f'Unsupported LIVE_EXCHANGE: {EXCHANGE}'
    key,secret,password=_credentials(EXCHANGE)
    if not key or not secret: return f'{EXCHANGE.upper()}_API_KEY / {EXCHANGE.upper()}_API_SECRET not set'
    if EXCHANGE in ('okx','bitget','kucoin') and not password: return f'{EXCHANGE.upper()}_API_PASSPHRASE not set'
    if not os.getenv('DASHBOARD_PASSWORD',''): return 'DASHBOARD_PASSWORD not set (required for live trading)'
    if EXCHANGE == 'hyrotrader' and _nonneg('HYRO_INITIAL_BALANCE', 0) <= 0:
        return 'HYRO_INITIAL_BALANCE not set (HyroTrader account size is required to enforce the 3% max-loss-per-trade and drawdown rules)'
    return None

def _client():
    import ccxt
    if EXCHANGE not in EXCHANGES: raise LiveError(f'Unsupported LIVE_EXCHANGE: {EXCHANGE}')
    key,secret,password=_credentials(EXCHANGE)
    if not key or not secret: raise LiveError(f'Missing {EXCHANGE.upper()} API credentials')
    opts={'apiKey':key,'secret':secret,'enableRateLimit':True,'timeout':20000,
          'options':{'defaultType':'future' if EXCHANGE=='binance' else 'swap'}}
    if password: opts['password']=password
    cls=getattr(ccxt,EXCHANGES[EXCHANGE])
    client=cls(opts)
    if EXCHANGE == 'hyrotrader': client.enable_demo_trading(True)    # api-demo.bybit.com: where HyroTrader accounts live
    return client

def _base_symbol(internal):
    s=str(internal).upper().replace('/','_').replace(':','_')
    if s.endswith('_USDT'): return s[:-5]
    if s.endswith('USDT'): return s[:-4]
    return s.split('_')[0]

def _market(client, internal):
    client.load_markets()
    base=_base_symbol(internal)
    candidates=[]
    for sym,m in client.markets.items():
        if m.get('active') is False or not m.get('swap') or not m.get('linear') or m.get('settle')!='USDT': continue
        if m.get('base')==base and m.get('quote')=='USDT': candidates.append((sym,m))
    if not candidates: raise LiveError(f'{base}/USDT linear perpetual is not available on {EXCHANGE}')
    return candidates[0]

def _position(client, symbol, side):
    try: rows=client.fetch_positions([symbol])
    except Exception as e: raise LiveError(f'Cannot reconcile live positions on {EXCHANGE}: {type(e).__name__}: {e}') from e
    want='long' if side=='LONG' else 'short'
    for p in rows:
        contracts=float(p.get('contracts') or 0)
        pside=(p.get('side') or '').lower()
        if p.get('symbol')==symbol and contracts>0 and pside==want: return p
    return None

def _position_mode(client, symbol, market=None):
    """Return 'one-way' or 'hedge' using exchange-native evidence.

    CCXT versions may not implement fetch_position_mode for Bybit. Bybit V5
    exposes positionIdx on the position-list response: 0 = one-way, 1/2 = hedge.
    Never silently interpret an unsupported/missing response as one-way.
    """
    if _bybit_family():
        market_id = (market or client.market(symbol)).get('id') if hasattr(client, 'market') else (market or {}).get('id')
        if not market_id:
            raise LiveError('Cannot resolve Bybit market ID for position-mode verification')
        method = getattr(client, 'privateGetV5PositionList', None) or getattr(client, 'private_get_v5_position_list', None)
        if method is None:
            raise LiveError('Installed CCXT does not expose Bybit V5 position-list endpoint; update CCXT before live execution')
        response = method({'category': 'linear', 'symbol': market_id})
        rows = ((response or {}).get('result') or {}).get('list') or []
        if not rows:
            raise LiveError('Bybit returned no position-mode record for this market; cannot safely verify one-way mode')
        indices = {int(row.get('positionIdx')) for row in rows if row.get('positionIdx') is not None}
        if not indices:
            raise LiveError('Bybit position-mode response did not include positionIdx')
        if indices == {0}:
            return 'one-way'
        if indices.issubset({1, 2}):
            return 'hedge'
        raise LiveError(f'Bybit returned inconsistent positionIdx values: {sorted(indices)}')
    if hasattr(client, 'fetch_position_mode'):
        pm = client.fetch_position_mode(symbol)
        if isinstance(pm, dict) and 'hedged' in pm:
            return 'hedge' if bool(pm['hedged']) else 'one-way'
    raise LiveError(f'Cannot verify {EXCHANGE.upper()} position mode safely with this CCXT adapter')

def _tick_size(client, market):
    """Price tick size from exchange market data, or None when it cannot be determined."""
    market = market or {}
    pf = (market.get('info') or {}).get('priceFilter') or {}
    for v in (pf.get('tickSize'), (market.get('info') or {}).get('priceTick')):
        try:
            x = float(v)
            if x > 0: return x
        except (TypeError, ValueError): pass
    raw = (market.get('precision') or {}).get('price')
    try: raw = float(raw)
    except (TypeError, ValueError): return None
    if raw <= 0: return None
    mode = getattr(client, 'precisionMode', None)
    if mode == 2:                      # ccxt DECIMAL_PLACES
        return 10.0 ** -int(raw)
    if mode == 4 or raw < 1:           # ccxt TICK_SIZE (or an obviously fractional tick)
        return raw
    return None

def _price_tol(client, market, target):
    """Verification tolerance: one exchange tick, never tighter than the old float-noise floor."""
    floor = max(abs(float(target)) * 1e-7, 1e-8)
    tick = _tick_size(client, market)
    return max(tick, floor) if tick else floor

_BENIGN_WORDS = ('not modified', 'not be modified', 'no change', 'already', '110043', '110026')
def _benign(e):
    """True when an exchange rejects a setting only because it already has that value."""
    m = str(e).lower()
    return any(w in m for w in _BENIGN_WORDS)

def _prepare_margin(client, symbol, leverage):
    """Isolated margin + leverage. 'Already set' replies are fine; any other failure aborts the entry (fail closed)."""
    lev = int(leverage)
    try:
        # Bybit requires the leverage together with the margin-mode switch.
        client.set_margin_mode('isolated', symbol, {'leverage': lev} if _bybit_family() else {})
    except Exception as e:
        if not _benign(e):
            raise LiveError(f'Could not confirm isolated margin on {EXCHANGE}: {e}') from e
    try:
        client.set_leverage(lev, symbol)
    except Exception as e:
        if not _benign(e):
            raise LiveError(f'Could not set {lev}x leverage on {EXCHANGE}: {e}') from e

def _place_stop(client, symbol, side, amount, stop):
    """Exchange-side reduce-only stop-loss (unified CCXT stopLossPrice; works for Bybit and Bitget)."""
    stop_side = 'sell' if side == 'LONG' else 'buy'
    return client.create_order(symbol, 'market', stop_side, amount, None,
                               {'stopLossPrice': stop, 'reduceOnly': True})

def _protect(client, symbol, market, side, filled, stop, tp, avg):
    """Attach stop-loss (mandatory) and take-profit (best effort) on the exchange itself.
    Bybit: position-level trading-stop, so SL/TP show inside the position card and vanish when it closes.
    Others: reduce-only conditional orders. Raises if the STOP cannot be confirmed (caller flattens)."""
    long_ = side == 'LONG'
    if (long_ and stop >= avg) or (not long_ and stop <= avg):
        raise LiveError(f'Stop {stop} is on the wrong side of entry {avg}')
    # V18: tp None = TP MODE STRATEGY-MANAGED (no exchange TP, tp_verified None).
    # A configured TP that is invalid after tick rounding must FAIL protection (caller flattens),
    # never be silently dropped while reporting tp_verified True.
    tp_px = None
    if tp is not None:
        tp_px = float(client.price_to_precision(symbol, tp))
        if (long_ and not tp_px > avg) or (not long_ and not tp_px < avg):
            raise LiveError(f'Take-profit {tp_px} is on the wrong side of actual fill {avg} for {side}; refusing a trade whose configured TP cannot be placed')
    tp_mode = 'EXCHANGE' if tp_px is not None else 'STRATEGY-MANAGED'
    if _bybit_family():
        idx = 0
        for _ in range(8):
            pos = _position(client, symbol, side)
            if pos:
                idx = int((pos.get('info') or {}).get('positionIdx') or 0); break
            time.sleep(.35)
        req = {'category': 'linear', 'symbol': market['id'], 'tpslMode': 'Full', 'positionIdx': idx,
               'stopLoss': str(stop), 'slTriggerBy': 'MarkPrice'}
        if tp_px is not None: req.update(takeProfit=str(tp_px), tpTriggerBy='LastPrice')
        sl_tol = _price_tol(client, market, stop)
        tp_tol = _price_tol(client, market, tp_px) if tp_px is not None else None
        client.privatePostV5PositionTradingStop(req)     # ccxt raises on any non-zero retCode
        # A successful API response is not enough: verify the position actually reports
        # both protections before allowing the bot to record this as a live trade.
        verified = False
        for _ in range(8):
            pos = _position(client, symbol, side)
            info = (pos or {}).get('info') or {}
            got_sl = (pos or {}).get('stopLossPrice') or info.get('stopLoss')
            got_tp = (pos or {}).get('takeProfitPrice') or info.get('takeProfit')
            try:
                sl_ok = got_sl is not None and abs(float(got_sl) - float(stop)) <= sl_tol
                tp_chk = (tp_px is None) or (got_tp is not None and abs(float(got_tp) - float(tp_px)) <= tp_tol)
            except (TypeError, ValueError):
                sl_ok = tp_chk = False
            if sl_ok and tp_chk:
                verified = True
                break
            time.sleep(.35)
        if not verified:
            raise LiveError('Bybit accepted the trading-stop request but exchange position did not confirm the requested SL/TP; refusing an unprotected trade')
        return {'protection_mode': 'position-level', 'sl_order_id': None, 'tp_order_id': None, 'sl_verified': True,
                'tp_verified': True if tp_px is not None else None, 'tp_mode': tp_mode}
    amount = float(client.amount_to_precision(symbol, filled))
    stop_order = _place_stop(client, symbol, side, amount, stop)
    if not stop_order or not stop_order.get('id'):
        raise LiveError(f'{EXCHANGE} did not return a stop order ID')
    tp_order = None
    if tp_px is not None:
        tp_order = client.create_order(symbol, 'market', 'sell' if long_ else 'buy', amount, None,
                                       {'takeProfitPrice': tp_px, 'reduceOnly': True})
        if not tp_order or not tp_order.get('id'):
            raise LiveError(f'{EXCHANGE} did not confirm a take-profit order ID')

    # Bitget conditional/plan orders can be acknowledged before they are visible
    # in the regular open-order list. Require exchange read-back of the trigger
    # prices and reduce-only flags; an order ID or HTTP success alone is not proof.
    close_side = 'sell' if long_ else 'buy'
    def visible_trigger(order_id, target):
        # V18: strict match. Order ID (as returned at placement) AND trigger price AND
        # reduce-only AND closing side must all agree; an unrelated reduce-only order at
        # the same price can no longer satisfy verification.
        tol = _price_tol(client, market, target)
        for params in ({'trigger': True}, {'stop': True}, {}):
            try:
                rows = client.fetch_open_orders(symbol, None, None, dict(params)) or []
            except Exception:
                continue
            for row in rows:
                info = row.get('info') or {}
                ids = {str(x) for x in (row.get('id'), info.get('orderId'), info.get('planOrderId')) if x}
                if not order_id or str(order_id) not in ids: continue
                raw = (row.get('stopPrice') or row.get('triggerPrice') or row.get('stopLossPrice') or
                       row.get('takeProfitPrice') or info.get('triggerPrice') or info.get('stopLoss') or
                       info.get('takeProfit') or info.get('stopLossPrice') or info.get('takeProfitPrice'))
                reduce = row.get('reduceOnly')
                if reduce is None: reduce = info.get('reduceOnly', info.get('reduce_only'))
                row_side = str(row.get('side') or info.get('side') or '').lower()
                try: same_price = raw is not None and abs(float(raw)-float(target)) <= tol
                except (TypeError, ValueError): same_price = False
                if same_price and str(reduce).lower() in ('true','1','yes') and row_side == close_side:
                    return True
        return False

    verified = False
    for _ in range(8):
        sl_ok = visible_trigger(stop_order.get('id'), stop)
        tp_check = (tp_px is None) or visible_trigger(tp_order.get('id'), tp_px)
        if sl_ok and tp_check:
            verified = True
            break
        time.sleep(.35)
    if not verified:
        raise LiveError(f'{EXCHANGE} returned protective order acknowledgements but exchange open-order read-back did not verify the requested reduce-only SL/TP')
    return {'protection_mode': 'reduce-only-trigger-orders', 'sl_order_id': stop_order.get('id'),
            'tp_order_id': tp_order.get('id') if tp_order else None, 'sl_verified': True,
            'tp_verified': True if tp_px is not None else None, 'tp_mode': tp_mode}

# ---- HyroTrader rule guards (prop-firm breach = failed account). All limits are fail-closed. ----
# Rules (hyrotrader.com FAQ): native TP/SL on every position within 5 min, realized loss per trade <= 3% of the initial
# balance, 5% daily and up to 10% max drawdown. The bot sets the native stop at entry, sizes each trade so the stop-out
# loss stays under HYRO_MAX_LOSS_PCT (default 2, below Hyro's 3) and stops opening trades before the drawdown limits.
def _hyro_state_path():
    d = os.path.dirname(os.getenv('DB_PATH', '')) or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
    return os.path.join(d, 'hyro_state.json')

def _hyro_equity(bal):
    try: return float(((bal.get('info') or {}).get('result') or {}).get('list')[0]['totalEquity'])
    except Exception: pass
    t = (bal.get('total') or {}).get('USDT')
    if t is None: raise LiveError('Cannot read HyroTrader account equity; refusing to trade without drawdown protection')
    return float(t)

def _hyro_guard(bal):
    """Raise LiveError when daily / max drawdown block limits are reached (measured as % of the initial balance)."""
    import json
    initial = _nonneg('HYRO_INITIAL_BALANCE', 0)
    eq = _hyro_equity(bal)
    max_block = _nonneg('HYRO_MAX_DD_BLOCK_PCT', 8.0); day_block = _nonneg('HYRO_DAILY_DD_BLOCK_PCT', 4.0)
    if max_block and (initial - eq) / initial * 100 >= max_block:
        raise LiveError(f'HYRO GUARD: equity {eq:.2f} is {(initial-eq)/initial*100:.2f}% below the initial {initial:.2f} (block at {max_block}%). New entries are blocked to protect the account.')
    path = _hyro_state_path(); today = datetime.now(timezone.utc).strftime('%Y-%m-%d'); st = {}
    try:
        with open(path) as fh: st = json.load(fh)
    except Exception: st = {}
    if st.get('date') != today or not isinstance(st.get('start_equity'), (int, float)):
        st = {'date': today, 'start_equity': eq}
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + '.tmp'
            with open(tmp, 'w') as fh: json.dump(st, fh)
            os.replace(tmp, path)
        except Exception as e: log.warning('Could not persist HyroTrader day baseline: %s', e)
    loss_pct = (float(st['start_equity']) - eq) / initial * 100
    if day_block and loss_pct >= day_block:
        raise LiveError(f'HYRO GUARD: today\'s loss is {loss_pct:.2f}% of the initial balance (block at {day_block}%). No new entries until the next UTC day.')

def _hyro_cap_amount(client, symbol, market, amount, price, stop):
    """Shrink the order so a stop-out (plus fees) cannot lose more than HYRO_MAX_LOSS_PCT of the initial balance."""
    initial = _nonneg('HYRO_INITIAL_BALANCE', 0)
    max_loss = initial * min(_nonneg('HYRO_MAX_LOSS_PCT', 2.0), 3.0) / 100 * 0.9        # 10% slippage buffer, never above Hyro's 3%
    dist = abs(price - float(stop))
    if dist <= 0: raise LiveError('Stop-loss distance is zero; cannot size a HyroTrader trade')
    fee_per_unit = price * 0.0011                                                       # 2 x 0.055% taker, conservative
    loss = amount * (dist + fee_per_unit)
    if loss <= max_loss: return amount
    new_amount = float(client.amount_to_precision(symbol, max_loss / (dist + fee_per_unit)))
    amin = float(((market.get('limits') or {}).get('amount') or {}).get('min') or 0)
    if new_amount <= 0 or new_amount < amin:
        raise LiveError(f'HYRO GUARD: a stop at {stop} risks {loss:.2f} USDT, above the {max_loss:.2f} USDT per-trade cap, and the reduced size is below the exchange minimum. Use a tighter stop or a smaller leverage/margin.')
    log.warning('HyroTrader per-trade cap: size reduced %s -> %s (max loss %.2f USDT)', amount, new_amount, max_loss)
    return new_amount

def _utc_now():
    return datetime.now(timezone.utc).isoformat()

_BAL_LAST_SUCCESS = None
_BAL_LOCK = threading.Lock()

def balance():
    """Real USDT futures balance of the LIVE_EXCHANGE (read-only, cached 15 s).
    Failed reads never return prior values as fresh; they carry only the timestamp
    of the last successful synchronization for diagnosis.
    """
    global _BAL_LAST_SUCCESS
    _BAL_LOCK.acquire()
    now = time.time()
    c = _BAL_CACHE
    if c['v'] is not None and now - c['t'] < 15:
        result = dict(c['v']); _BAL_LOCK.release(); return result
    out = {'exchange': EXCHANGE, 'ok': False, 'last_attempt_at': _utc_now()}
    client = None
    try:
        client = _client(); b = client.fetch_balance()
        u = (b.get('total') or {}).get('USDT'); f = (b.get('free') or {}).get('USDT')
        used = (b.get('used') or {}).get('USDT')
        out.update(ok=True, total=float(u) if u is not None else None,
                    free=float(f) if f is not None else None,
                    used=float(used) if used is not None else None,
                    synced_at=_utc_now())
        _BAL_LAST_SUCCESS = out['synced_at']
    except Exception as e:
        out['error'] = f'{type(e).__name__}: {str(e)[:160]}'
        out['last_successful_sync'] = _BAL_LAST_SUCCESS
    finally:
        try: client and client.close()
        except Exception: pass
    c['t'], c['v'] = now, out
    _BAL_LOCK.release()
    return dict(out)
_BAL_CACHE = {'t': 0.0, 'v': None}

def _open_count(client):
    """Number of open USDT perpetual positions on the exchange account itself (includes ones the bot does not track)."""
    try: rows=client.fetch_positions(None,{'settleCoin':'USDT'} if _bybit_family() else {})
    except Exception as e: raise LiveError(f'Cannot count live positions on {EXCHANGE}: {type(e).__name__}: {e}') from e
    return sum(1 for p in rows if float(p.get('contracts') or 0)>0)

def _amount_coin(market, contracts):
    return float(contracts) * float(market.get('contractSize') or 1)

def open_position(internal_symbol, side, price, margin, leverage, sl, tp=None):
    if blocked_reason(): raise LiveError(blocked_reason())
    if EXCHANGE=='mexc':
        import mexc_live
        return mexc_live.open_position(internal_symbol,side,price,margin,leverage,sl,tp)
    client=_client(); symbol=None; entry_order=None
    _opening_add(internal_symbol)
    try:
        symbol,market=_market(client,internal_symbol)
        if _bybit_family() or EXCHANGE == 'bitget':
            try:
                mode = _position_mode(client, symbol, market)
                if mode != 'one-way':
                    raise LiveError(f'{EXCHANGE.upper()} is in hedge mode; switch the USDT perpetual account to one-way mode before live execution')
            except LiveError:
                raise
            except Exception as e:
                raise LiveError(f'Cannot verify {EXCHANGE.upper()} position mode safely: {e}') from e
        n_open=_open_count(client)
        if n_open>=MAX_POSITIONS:
            raise LiveError(f'{EXCHANGE} already has {n_open} open position(s) (limit {MAX_POSITIONS}, counted on the exchange itself, including any the bot is not tracking); not opening {symbol}')
        if _position(client,symbol,side): raise LiveError(f'{symbol} already has a {side} position on {EXCHANGE}; refusing duplicate entry')
        _prepare_margin(client,symbol,min(leverage,MAX_LEVERAGE))
        ticker=client.fetch_ticker(symbol); live_price=float(ticker.get('last') or price)
        if live_price<=0: raise LiveError('Exchange returned an invalid live price')
        try: bal_now=client.fetch_balance(); free=float((bal_now.get('free') or {}).get('USDT') or 0)
        except Exception as e: raise LiveError(f'Cannot read free USDT on {EXCHANGE}: {type(e).__name__}: {e}') from e
        if _hyro(): _hyro_guard(bal_now)
        use_margin=min(float(margin),MARGIN,free*0.8)      # keep 20% of free balance for fees / exchange margin buffer
        if use_margin<=0: raise LiveError(f'No free USDT on {EXCHANGE} (free {free})')
        notional=use_margin*int(min(leverage,MAX_LEVERAGE))
        raw_qty=notional/live_price
        amount=float(client.amount_to_precision(symbol,raw_qty))
        if amount<=0 or amount < float((market.get('limits') or {}).get('amount',{}).get('min') or 0):
            raise LiveError(f'Order size below {EXCHANGE} minimum for {symbol}')
        min_cost=float(((market.get('limits') or {}).get('cost') or {}).get('min') or 0)
        if min_cost and amount*live_price < min_cost:
            raise LiveError(f'Order value {amount*live_price:.2f} USDT is below the {EXCHANGE} minimum of {min_cost} USDT for {symbol}; raise LIVE_MARGIN_USDT')
        if _hyro(): amount=_hyro_cap_amount(client,symbol,market,amount,live_price,client.price_to_precision(symbol,sl))
        order_side='buy' if side=='LONG' else 'sell'
        params={'clientOrderId':'mbot'+str(int(time.time()*1000))}
        if EXCHANGE=='bitget': params['marginMode']='isolated'   # CCXT's Bitget default is cross
        entry_order=client.create_order(symbol,'market',order_side,amount,None,params)
        # Resolve actual exchange fill; never substitute a simulated entry.
        for _ in range(8):
            try:
                entry_order=client.fetch_order(entry_order['id'],symbol)
                if entry_order.get('status') in ('closed','filled') or float(entry_order.get('filled') or 0)>0: break
            except Exception: pass
            time.sleep(.35)
        filled=float(entry_order.get('filled') or 0)
        avg=float(entry_order.get('average') or entry_order.get('price') or 0)
        if filled<=0 or avg<=0:
            raise LiveError('Market order submitted but actual fill could not be confirmed; check exchange app before retrying')
        # Place an exchange-side reduce-only stop immediately. Fail closed and flatten if rejected.
        stop_side='sell' if side=='LONG' else 'buy'
        stop=float(client.price_to_precision(symbol,sl))
        try:
            protection = _protect(client,symbol,market,side,filled,stop,tp,avg)
        except Exception as stop_error:
            try:
                client.create_order(symbol,'market',stop_side,float(client.amount_to_precision(symbol,filled)),None,{'reduceOnly':True})
                flat=False
                for _ in range(10):
                    time.sleep(.4)
                    if not _position(client,symbol,side): flat=True; break
                if not flat: raise LiveError('Emergency close order submitted but position remains open')
            except Exception as close_error:
                _latch_protection_failed(internal_symbol, side, f'stop error: {stop_error}; close error: {close_error}')
                raise LiveError(f'CRITICAL: protective stop rejected and emergency close is NOT confirmed. Verify {symbol} position immediately. Stop error: {stop_error}; close error: {close_error}')
            raise LiveError(f'Protective stop unsupported/rejected on {EXCHANGE}; emergency close confirmed. No bot position recorded. {stop_error}')
        pos=_position(client,symbol,side)
        if not pos: raise LiveError('Entry fill confirmed but position reconciliation failed; check exchange app immediately')
        qty=_amount_coin(market, float(pos.get('contracts') or filled))
        used_margin=float(pos.get('initialMargin') or pos.get('collateral') or (qty*avg/int(min(leverage,MAX_LEVERAGE))))
        _PROTECTION_DETAILS[str(internal_symbol).upper()] = {
            'exchange_entry_order_id': entry_order.get('id'),
            'exchange_sl_order_id': protection.get('sl_order_id'),
            'exchange_tp_order_id': protection.get('tp_order_id'),
            'protection_status': 'VERIFIED', 'protection_mode': protection.get('protection_mode'),
            'sl_verified': bool(protection.get('sl_verified')), 'tp_verified': protection.get('tp_verified'),
            'tp_mode': protection.get('tp_mode'),
            'exchange_position_id': (pos.get('info') or {}).get('positionIdx')}
        return qty,avg,used_margin
    except LiveError: raise
    except Exception as e: raise LiveError(f'{EXCHANGE} live entry failed: {type(e).__name__}: {e}') from e
    finally:
        _opening_done(internal_symbol)
        try: client.close()
        except Exception: pass

def _cancel_reduce_only(client,symbol):
    """Cancel leftover protective orders. Stop-loss orders live in a separate 'conditional/plan' list on Bybit and Bitget,
    so both the normal and the trigger lists are checked; a stale reduce-only stop must never survive into the next trade."""
    seen=set()
    for extra in ({}, {'stop':True}, {'trigger':True}):
        try: orders=client.fetch_open_orders(symbol,None,None,dict(extra))
        except Exception as e:
            log.debug('open-order query %s failed on %s: %s',extra,EXCHANGE,e); continue
        for o in orders or []:
            oid=o.get('id')
            if not oid or oid in seen: continue
            info=o.get('info') or {}
            reduce=o.get('reduceOnly') or info.get('reduceOnly') or info.get('reduce_only')
            trig=o.get('stopPrice') or o.get('triggerPrice') or o.get('stopLossPrice') or info.get('triggerPrice') or info.get('stopLoss')
            if reduce or trig:
                seen.add(oid)
                try: client.cancel_order(oid,symbol,dict(extra))
                except Exception: log.warning('Could not cancel old protective order %s',oid)

def close_position(internal_symbol,side,price):
    if EXCHANGE=='mexc':
        import mexc_live; return mexc_live.close_position(internal_symbol,side,price)
    client=_client()
    try:
        symbol,market=_market(client,internal_symbol)
        p=_position(client,symbol,side)
        if not p:
            clear_protection_failed(internal_symbol); return
        contracts=float(p.get('contracts') or 0)
        amount=float(client.amount_to_precision(symbol,contracts))
        if amount<=0: return
        _cancel_reduce_only(client,symbol)
        params={'reduceOnly':True}
        order=client.create_order(symbol,'market','sell' if side=='LONG' else 'buy',amount,None,params)
        fill_price=float(order.get('average') or order.get('price') or 0)
        if order.get('id'):
            try:
                final=client.fetch_order(order['id'],symbol)
                fill_price=float(final.get('average') or final.get('price') or fill_price)
            except Exception: pass
        for _ in range(10):
            time.sleep(.4)
            if not _position(client,symbol,side):
                clear_protection_failed(internal_symbol); return fill_price or None
        raise LiveError(f'Close submitted but {symbol} still appears open on {EXCHANGE}; will not mark locally closed')
    except LiveError: raise
    except Exception as e: raise LiveError(f'{EXCHANGE} live close failed: {type(e).__name__}: {e}') from e
    finally:
        try: client.close()
        except Exception: pass

def attach_stop(internal_symbol, side, stop):
    """V19 SL WATCHDOG: attach an exchange-side stop-loss to an ALREADY OPEN position that has none, then verify it
    through the same read-back used at entry. Raises LiveError if the stop cannot be confirmed (caller flattens)."""
    if EXCHANGE=='mexc':
        raise LiveError('attach_stop is not supported on MEXC; watchdog will flatten instead')
    client=_client()
    try:
        symbol,market=_market(client,internal_symbol)
        p=_position(client,symbol,side)
        if not p: raise LiveError(f'{symbol} has no open {side} position on {EXCHANGE}')
        info=p.get('info') or {}
        avg=float(p.get('entryPrice') or info.get('avgPrice') or 0)
        mark=float(p.get('markPrice') or info.get('markPrice') or 0)
        contracts=float(p.get('contracts') or 0)
        ref=mark or avg
        if ref<=0: raise LiveError('No usable reference price for the position')
        stop=float(client.price_to_precision(symbol,stop))
        long_=side=='LONG'
        if (long_ and stop>=ref) or (not long_ and stop<=ref):
            raise LiveError(f'Stop {stop} is already beyond mark {ref} for {side}; cannot attach')
        _protect(client,symbol,market,side,contracts,stop,None,ref)     # tp=None: an existing exchange TP is left untouched
        _POS_CACHE['t']=0.0                                              # next positions() call re-reads the exchange
        return {'ok':True,'stop':stop,'mark':ref}
    except LiveError: raise
    except Exception as e: raise LiveError(f'{EXCHANGE} attach_stop failed: {type(e).__name__}: {e}') from e
    finally:
        try: client.close()
        except Exception: pass


def attach_take_profit(internal_symbol, side, take_profit):
    """Attach and verify an exchange-side TP on an already-open Bybit linear position.
    Sends TP only (never overwrites the existing SL); fails closed if exchange read-back
    does not confirm the requested target."""
    if not _bybit_family():
        raise LiveError(f'watchdog TP attachment is not implemented for {EXCHANGE}; existing SL is left untouched')
    client = _client()
    try:
        symbol, market = _market(client, internal_symbol)
        p = _position(client, symbol, side)
        if not p:
            raise LiveError(f'{symbol} has no open {side} position on {EXCHANGE}')
        info = p.get('info') or {}
        entry = float(p.get('entryPrice') or info.get('avgPrice') or 0)
        mark = float(p.get('markPrice') or info.get('markPrice') or entry)
        qty = float(p.get('contracts') or 0)
        if entry <= 0 or qty <= 0:
            raise LiveError('Position entry/quantity is unavailable; TP not attached')
        tp = float(client.price_to_precision(symbol, take_profit))
        if (side == 'LONG' and tp <= entry) or (side == 'SHORT' and tp >= entry):
            raise LiveError(f'TP {tp} is not on the profit side of entry {entry} for {side}')
        idx = int(info.get('positionIdx') or 0)
        client.privatePostV5PositionTradingStop({
            'category': 'linear', 'symbol': market['id'], 'tpslMode': 'Full',
            'positionIdx': idx, 'takeProfit': str(tp), 'tpTriggerBy': 'LastPrice'
        })
        tol = _price_tol(client, market, tp)
        verified = False
        for _ in range(10):
            current = _position(client, symbol, side)
            ci = (current or {}).get('info') or {}
            got = (current or {}).get('takeProfitPrice') or ci.get('takeProfit')
            try:
                verified = got is not None and abs(float(got) - tp) <= tol
            except (TypeError, ValueError):
                verified = False
            if verified:
                break
            time.sleep(.4)
        if not verified:
            raise LiveError('Bybit accepted TP request but the position did not confirm the TP on read-back')
        _POS_CACHE['t'] = 0.0
        return {'ok': True, 'tp': tp, 'mark': mark, 'tp_verified': True}
    except LiveError:
        raise
    except Exception as e:
        raise LiveError(f'{EXCHANGE} attach TP failed: {type(e).__name__}: {e}') from e
    finally:
        try: client.close()
        except Exception: pass

def is_open(internal_symbol,side):
    if EXCHANGE=='mexc':
        import mexc_live; return mexc_live.is_open(internal_symbol,side)
    client=_client()
    try:
        symbol,_=_market(client,internal_symbol)
        open_=bool(_position(client,symbol,side))
        if not open_: clear_protection_failed(internal_symbol)
        return open_
    except LiveError: raise
    except Exception as e: raise LiveError(f'{EXCHANGE} position check failed: {e}') from e
    finally:
        try: client.close()
        except Exception: pass

def fee_rates(symbol):
    if EXCHANGE=='mexc':
        import mexc_live; return mexc_live.fee_rates(symbol)
    client=_client()
    try:
        sym,_=_market(client,symbol)
        f=client.fetch_trading_fee(sym)
        return {'taker':float(f.get('taker') or 0),'maker':float(f.get('maker') or 0),'source':'exchange_account'}
    finally:
        try: client.close()
        except Exception: pass


def preflight():
    """Read-only readiness report for the selected LIVE_EXCHANGE. Never places, changes or cancels anything."""
    out={'exchange':EXCHANGE,'live_requested':REQUESTED,'blocked_reason':blocked_reason(),'checks':{}}
    if EXCHANGE not in EXCHANGES:
        out['checks']['exchange']='unsupported'; return out
    key,secret,password=_credentials(EXCHANGE)
    out['checks']['api_key_set']=bool(key); out['checks']['api_secret_set']=bool(secret)
    if EXCHANGE in ('okx','bitget','kucoin'): out['checks']['passphrase_set']=bool(password)
    if not key or not secret:
        return out
    client=None
    try:
        client=_client(); client.load_markets()
        out['checks']['markets']=sum(1 for m in client.markets.values() if m.get('swap') and m.get('linear') and m.get('settle')=='USDT')
        try:
            bal=client.fetch_balance(); out['checks']['private_api']='ok'; out['checks']['usdt_total']=(bal.get('total') or {}).get('USDT')
        except Exception as e:
            out['checks']['private_api']=f'FAILED: {type(e).__name__}: {str(e)[:200]}'
        try:
            btc,_=_market(client,'BTC_USDT'); out['checks']['btc_perp']=btc
            if _bybit_family() or EXCHANGE == 'bitget':
                mode = _position_mode(client, btc, _market(client, 'BTC_USDT')[1])
                out['checks']['position_mode'] = mode
                out['checks']['hedged_mode'] = (mode == 'hedge')
                out['checks']['position_mode_ready'] = (mode == 'one-way')
            if _hyro():
                out['checks']['environment'] = 'Bybit DEMO (api-demo.bybit.com)'
                out['checks']['hyro_initial_balance'] = _nonneg('HYRO_INITIAL_BALANCE', 0) or 'NOT SET'
                out['checks']['hyro_max_loss_pct'] = min(_nonneg('HYRO_MAX_LOSS_PCT', 2.0), 3.0)
                out['checks']['hyro_daily_dd_block_pct'] = _nonneg('HYRO_DAILY_DD_BLOCK_PCT', 4.0)
                out['checks']['hyro_max_dd_block_pct'] = _nonneg('HYRO_MAX_DD_BLOCK_PCT', 8.0)
        except Exception as e:
            out['checks']['position_mode']=f'unknown ({type(e).__name__})'
    except Exception as e:
        out['checks']['error']=f'{type(e).__name__}: {str(e)[:200]}'
    finally:
        try: client and client.close()
        except Exception: pass
    return out


_POS_CACHE = {'t': 0.0, 'v': None}
_POS_LAST_SUCCESS = None
_POS_LOCK = threading.Lock()
def positions(force=False):
    """Open USDT perpetual positions read straight from the LIVE_EXCHANGE account (read-only, cached 8 s).
    Includes positions the bot is not tracking, with the exchange-side SL/TP when the exchange reports them."""
    global _POS_LAST_SUCCESS
    _POS_LOCK.acquire()
    now = time.time(); c = _POS_CACHE
    if not force and c['v'] is not None and now - c['t'] < 8:
        result = dict(c['v']); _POS_LOCK.release(); return result
    out = {'exchange': EXCHANGE, 'ok': False, 'items': [], 'last_attempt_at': _utc_now()}
    client = None
    try:
        client = _client()
        rows = client.fetch_positions(None, {'settleCoin': 'USDT'} if _bybit_family() else {})
        for p in rows or []:
            n = float(p.get('contracts') or 0)
            if n <= 0: continue
            info = p.get('info') or {}
            def f(*vals):
                for v in vals:
                    try:
                        x = float(v)
                        if x > 0: return x
                    except (TypeError, ValueError): pass
                return None
            size = float(p.get('contractSize') or 1)
            market = p.get('symbol') or ''
            # CCXT linear symbols commonly look like ETH/USDT:USDT. Strip settlement
            # suffixes and normalize to the application's canonical ETH_USDT key.
            base_quote = str(market).split(':', 1)[0].split('/')
            if len(base_quote) != 2 or base_quote[1].upper() != 'USDT':
                continue
            base = base_quote[0].upper()
            side_raw = str(p.get('side') or info.get('side') or '').lower()
            if side_raw not in ('long', 'short'):
                continue
            mm_raw = str(p.get('marginMode') or info.get('marginMode') or '').lower()
            if not mm_raw:
                mm_raw = {'0': 'cross', '1': 'isolated'}.get(str(info.get('tradeMode', '')), '')
            margin_mode = ('isolated' if mm_raw.startswith('isol') else 'cross' if mm_raw.startswith('cross') else None)
            sl_px = f(p.get('stopLossPrice'), info.get('stopLoss'))
            tp_px = f(p.get('takeProfitPrice'), info.get('takeProfit'))
            entry = f(p.get('entryPrice'), info.get('avgPrice'))
            mark = f(p.get('markPrice'), info.get('markPrice'))
            pnl_raw = p.get('unrealizedPnl')
            if pnl_raw is None:
                pnl_raw = info.get('unrealisedPnl', info.get('unrealizedPnl', 0))
            out['items'].append({
                'symbol': base + '_USDT', 'exchange_symbol': market, 'side': side_raw.upper(),
                'qty': n * size, 'contracts': n, 'contract_size': size,
                'entry': entry, 'mark': mark,
                'pnl': float(pnl_raw or 0), 'margin': f(p.get('initialMargin'), p.get('collateral'), info.get('positionIM')),
                'leverage': f(p.get('leverage'), info.get('leverage')), 'liq': f(p.get('liquidationPrice'), info.get('liqPrice')),
                'sl': sl_px, 'tp': tp_px, 'margin_mode': margin_mode,
                'protection_status': 'PROTECTED' if sl_px is not None else 'UNPROTECTED',
                'tp_mode': 'EXCHANGE' if tp_px is not None else 'STRATEGY-MANAGED',
                'position_id': info.get('positionIdx'), 'exchange_updated_at': p.get('timestamp') or info.get('updatedTime')})
        out['ok'] = True
        out['synced_at'] = _utc_now()
        out['last_successful_sync'] = out['synced_at']
        _POS_LAST_SUCCESS = out['synced_at']
    except Exception as e:
        out['error'] = f'{type(e).__name__}: {str(e)[:160]}'
        out['last_successful_sync'] = _POS_LAST_SUCCESS
    finally:
        try: client and client.close()
        except Exception: pass
    c['t'], c['v'] = now, out
    _POS_LOCK.release()
    return dict(out)
