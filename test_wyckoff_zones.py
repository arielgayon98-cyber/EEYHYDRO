import os, tempfile, sys
os.environ['DB_PATH'] = os.path.join(tempfile.mkdtemp(), 'zones.db')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app

def candle(i, base, hi, lo):
    return {'time': i * 900, 'open': base, 'high': hi, 'low': lo, 'close': base, 'volume': 100}

candles = []
for i in range(90):
    base = 100 + (5 if 8 <= i % 20 <= 12 else 0)
    candles.append(candle(i, base, base + 2 + (3 if i % 7 == 0 else 0), base - 2 - (3 if i % 11 == 0 else 0)))
z = app.wyckoff_sr_zones(candles, '15m')
assert z['atr'] and z['support'] and z['resistance'], z
zones = {'15m': z, '1h': {'support': [], 'resistance': []}}
long = app.wyckoff_tp_targets(zones, 'LONG', 90)
short = app.wyckoff_tp_targets(zones, 'SHORT', 120)
assert long and all(x['price'] > 90 for x in long), long
assert short and all(x['price'] < 120 for x in short), short
print('PASS: confirmed Wyckoff zones + directional TP candidates')
