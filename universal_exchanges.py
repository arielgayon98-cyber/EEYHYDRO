"""Secure multi-exchange USDT perpetual account registry and public market scanner.
Live order execution is intentionally not wired to the legacy MEXC executor.
"""
import os, json, sqlite3, uuid, time
from cryptography.fernet import Fernet, InvalidToken

SUPPORTED = {
    'mexc':'mexc', 'bybit':'bybit', 'binance':'binanceusdm', 'okx':'okx',
    'kucoin':'kucoinfutures', 'bingx':'bingx', 'bitget':'bitget', 'gateio':'gateio',
    # HyroTrader prop-firm accounts are Bybit DEMO-trading accounts (api-demo.bybit.com) with their own API keys.
    'hyrotrader':'bybit'
}

def _fernet():
    key=os.getenv('EXCHANGE_ENCRYPTION_KEY','').strip()
    if not key:
        raise RuntimeError('Set EXCHANGE_ENCRYPTION_KEY to a persistent Fernet key before adding API credentials.')
    return Fernet(key.encode())

def _connect(db_path):
    c=sqlite3.connect(db_path, timeout=30); c.row_factory=sqlite3.Row
    c.execute('''CREATE TABLE IF NOT EXISTS exchange_accounts (
      id TEXT PRIMARY KEY, exchange_id TEXT NOT NULL, label TEXT NOT NULL,
      api_key_enc TEXT NOT NULL, secret_enc TEXT NOT NULL, password_enc TEXT,
      created_at TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1)''')
    c.commit(); return c

def list_accounts(db_path):
    c=_connect(db_path)
    try: return [dict(id=r['id'], exchange=r['exchange_id'], label=r['label'], enabled=bool(r['enabled']), api_key_mask='••••'+_decrypt(r['api_key_enc'])[-4:]) for r in c.execute('SELECT * FROM exchange_accounts ORDER BY created_at')]
    finally: c.close()

def _decrypt(v): return _fernet().decrypt(v.encode()).decode()
def _encrypt(v): return _fernet().encrypt(v.encode()).decode()

def add_account(db_path, exchange, label, api_key, secret, password=''):
    exchange=(exchange or '').lower().strip()
    if exchange not in SUPPORTED: raise ValueError('Unsupported exchange')
    if not api_key or not secret: raise ValueError('API key and secret are required')
    if len(api_key)>512 or len(secret)>1024 or len(password)>1024: raise ValueError('Credential value too long')
    aid=uuid.uuid4().hex
    c=_connect(db_path)
    try:
        c.execute('INSERT INTO exchange_accounts(id,exchange_id,label,api_key_enc,secret_enc,password_enc,created_at) VALUES(?,?,?,?,?,?,?)',
          (aid,exchange,(label or exchange)[:60],_encrypt(api_key),_encrypt(secret),_encrypt(password) if password else None,time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())))
        c.commit()
    finally: c.close()
    return {'id':aid,'exchange':exchange,'label':(label or exchange)[:60],'enabled':True,'status':'saved_not_tested'}

def get_credentials(db_path, exchange_id):
    """Decrypted (key, secret, password) of the first enabled saved account of this exchange, or None.
    Used by live execution for HyroTrader so the API can be pasted in the app instead of Render env vars."""
    try:
        c=_connect(db_path)
        try: r=c.execute('SELECT * FROM exchange_accounts WHERE exchange_id=? AND enabled=1 ORDER BY created_at DESC LIMIT 1',(exchange_id,)).fetchone()
        finally: c.close()
        if not r: return None
        return _decrypt(r['api_key_enc']), _decrypt(r['secret_enc']), (_decrypt(r['password_enc']) if r['password_enc'] else '')
    except Exception:
        return None

def delete_account(db_path, aid):
    c=_connect(db_path)
    try: cur=c.execute('DELETE FROM exchange_accounts WHERE id=?',(aid,)); c.commit(); return cur.rowcount>0
    finally: c.close()

def _account(db_path, aid):
    c=_connect(db_path)
    try: r=c.execute('SELECT * FROM exchange_accounts WHERE id=?',(aid,)).fetchone()
    finally: c.close()
    if not r: raise ValueError('Exchange account not found')
    return dict(r)

def _client(ex, private=None):
    import ccxt
    opts={'enableRateLimit':True,'timeout':15000}
    if private:
        opts.update(apiKey=_decrypt(private['api_key_enc']), secret=_decrypt(private['secret_enc']))
        if private.get('password_enc'): opts['password']=_decrypt(private['password_enc'])
    cls=getattr(ccxt,ex)
    if ex=='binanceusdm': opts['options']={'defaultType':'future'}
    elif ex=='kucoinfutures': opts['options']={'defaultType':'swap'}
    else: opts['options']={'defaultType':'swap'}
    return cls(opts)

def test_account(db_path, aid):
    row=_account(db_path,aid); ex=SUPPORTED[row['exchange_id']]
    client=_client(ex,row)
    if row['exchange_id']=='hyrotrader': client.enable_demo_trading(True)     # HyroTrader = Bybit demo environment
    try:
        client.load_markets()
        # Read-only balance check validates private credentials; never submits orders.
        bal=client.fetch_balance()
        total=(bal.get('total') or {}).get('USDT')
        return {'ok':True,'exchange':row['exchange_id'],'label':row['label'],'private_api':'connected','usdt_total':total,'market_count':sum(1 for m in client.markets.values() if m.get('swap') and m.get('linear') and m.get('settle')=='USDT')}
    finally: client.close()

def scan_markets(exchange, limit=500):
    exchange=(exchange or '').lower().strip()
    if exchange not in SUPPORTED: raise ValueError('Unsupported exchange')
    limit=max(1,min(500,int(limit)))
    client=_client(SUPPORTED[exchange])
    try:
        markets=client.load_markets()
        tickers=client.fetch_tickers()
        rows=[]
        for symbol,m in markets.items():
            if not (m.get('active') is not False and m.get('swap') and m.get('linear') and m.get('settle')=='USDT' and m.get('quote')=='USDT'):
                continue
            t=tickers.get(symbol) or {}
            qv=t.get('quoteVolume')
            if qv is None:
                last=t.get('last') or 0; bv=t.get('baseVolume') or 0; qv=float(last)*float(bv)
            try: qv=float(qv or 0); last=float(t.get('last') or 0)
            except (TypeError,ValueError): continue
            if qv<=0 or last<=0: continue
            rows.append({'symbol':symbol,'base':m.get('base'),'last':last,'quote_volume_24h':qv,'change_pct':t.get('percentage')})
        rows.sort(key=lambda x:x['quote_volume_24h'],reverse=True)
        return {'exchange':exchange,'market_type':'USDT_PERPETUAL','count':min(limit,len(rows)),'available':len(rows),'markets':rows[:limit],'ranked_by':'24h quote volume','execution_enabled':False}
    finally: client.close()
