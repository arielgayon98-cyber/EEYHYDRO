"""MEXC USDT-M futures live execution. OFF unless LIVE_TRADING=true in the environment.

Env:
  LIVE_TRADING        false (default) = paper only. true = new entries are REAL orders.
  MEXC_API_KEY / MEXC_API_SECRET   futures key. Never give it withdraw permission.
  LIVE_MARGIN_USDT    max real margin per trade (default 5)
  LIVE_MAX_LEVERAGE   max real leverage (default 5)
  LIVE_MAX_POSITIONS  max real positions at once, bot + manual (default 1)
  DASHBOARD_PASSWORD  required for live mode (otherwise anyone with the URL could trade)
"""
import hashlib, hmac, json, logging, math, os, time, uuid
from decimal import Decimal
import requests

log = logging.getLogger("mexc_live")
BASE = os.getenv("MEXC_PRIVATE_BASE", "https://api.mexc.com").rstrip("/")


class LiveError(RuntimeError):
    pass


def _f(name, default):
    try:
        v = float(os.getenv(name, default))
        return v if math.isfinite(v) and v > 0 else float(default)
    except ValueError:
        return float(default)


KEY = os.getenv("MEXC_API_KEY", "").strip()
SECRET = os.getenv("MEXC_API_SECRET", "").strip()
REQUESTED = os.getenv("LIVE_TRADING", "false").strip().lower() in ("1", "true", "yes", "on")
MARGIN = _f("LIVE_MARGIN_USDT", "5")
MAX_LEVERAGE = max(1, int(_f("LIVE_MAX_LEVERAGE", "5")))
MAX_POSITIONS = max(1, int(_f("LIVE_MAX_POSITIONS", "1")))


def blocked_reason():
    if not REQUESTED:
        return "LIVE_TRADING is off"
    if not KEY or not SECRET:
        return "MEXC_API_KEY / MEXC_API_SECRET not set"
    if not os.getenv("DASHBOARD_PASSWORD", ""):
        return "DASHBOARD_PASSWORD not set (required for live trading)"
    return None


def _request(method, path, params=None, body=None):
    if not KEY or not SECRET:
        raise LiveError("MEXC API key not set")
    ts = str(int(time.time() * 1000))
    if method == "GET":
        text = "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
        url, data = BASE + path + ("?" + text if text else ""), None
    else:
        text = json.dumps(body, separators=(",", ":"))
        url, data = BASE + path, text
    sig = hmac.new(SECRET.encode(), (KEY + ts + text).encode(), hashlib.sha256).hexdigest()
    headers = {"ApiKey": KEY, "Request-Time": ts, "Signature": sig, "Content-Type": "application/json"}
    try:
        r = requests.request(method, url, data=data, headers=headers, timeout=8)
        out = r.json()
    except (requests.RequestException, ValueError) as e:
        raise LiveError(f"MEXC request failed: {type(e).__name__}") from e
    if r.status_code != 200 or not isinstance(out, dict) or out.get("success") is not True:
        code = out.get("code") if isinstance(out, dict) else r.status_code
        msg = out.get("message", "") if isinstance(out, dict) else ""
        raise LiveError(f"MEXC error {code}: {msg}")
    return out.get("data")


_specs = {}


def contract_spec(symbol):
    hit = _specs.get(symbol)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    try:
        r = requests.get(BASE + "/api/v1/contract/detail", params={"symbol": symbol}, timeout=8)
        d = r.json()["data"]
        if isinstance(d, list):
            d = next(x for x in d if x.get("symbol") == symbol)
        float(d["contractSize"])
    except Exception as e:
        raise LiveError(f"could not read contract info for {symbol}") from e
    _specs[symbol] = (time.time(), d)
    return d


def positions(symbol):
    rows = _request("GET", "/api/v1/private/position/open_positions", {"symbol": symbol}) or []
    return [p for p in rows if p.get("symbol") == symbol and float(p.get("holdVol") or 0) > 0]


def _round_step(value, step):
    step = Decimal(str(step))
    return float((Decimal(str(value)) / step).to_integral_value() * step)


def open_position(symbol, side, price, margin, leverage, sl, tp):
    """Places a real isolated market order with exchange-side SL (and TP if given).
    Returns (qty_in_coins, entry, margin). Raises LiveError if nothing was opened."""
    spec = contract_spec(symbol)
    size = float(spec["contractSize"])
    step = float(spec.get("volUnit") or 1)
    min_vol = float(spec.get("minVol") or 1)
    vol = math.floor(margin * leverage / (price * size) / step + 1e-9) * step
    if vol < min_vol:
        need = min_vol * price * size / leverage
        raise LiveError(f"margin too small for {symbol}: needs about {need:.2f} USDT at {leverage}x (LIVE_MARGIN_USDT)")
    if positions(symbol):
        raise LiveError(f"{symbol} already has a position on your MEXC account; not touching it")
    unit = spec.get("priceUnit") or 0.00000001
    body = {"symbol": symbol, "price": price, "vol": int(vol) if vol == int(vol) else vol,
            "leverage": int(leverage), "side": 1 if side == "LONG" else 3, "type": 5, "openType": 1,
            "externalOid": "tbes" + uuid.uuid4().hex[:24],
            "stopLossPrice": _round_step(sl, unit), "lossTrend": 2}
    if tp:
        body["takeProfitPrice"] = _round_step(tp, unit)
        body["profitTrend"] = 1
    send_error = None
    try:
        _request("POST", "/api/v1/private/order/create", body=body)
    except LiveError as e:
        send_error = e          # a timeout does not prove the order failed: check the account below
    for _ in range(4):
        time.sleep(0.6)
        try:
            found = positions(symbol)
        except LiveError:
            continue
        for p in found:
            if int(p.get("positionType", 0)) == (1 if side == "LONG" else 2):
                entry = float(p.get("holdAvgPrice") or price)
                qty = float(p["holdVol"]) * size
                return qty, entry, float(p.get("im") or qty * entry / leverage)
    if send_error:
        raise send_error
    raise LiveError(f"order for {symbol} was sent but no position appeared; CHECK YOUR MEXC APP")


def close_position(symbol, side, price):
    """Market-closes the matching position. Returns normally only when MEXC shows it flat."""
    kind = 1 if side == "LONG" else 2
    mine = [p for p in positions(symbol) if int(p.get("positionType", 0)) == kind]
    if not mine:
        return              # already closed on the exchange (SL / TP / liquidation / by hand)
    for p in mine:
        vol = float(p["holdVol"])
        _request("POST", "/api/v1/private/order/create", body={
            "symbol": symbol, "price": price, "vol": int(vol) if vol == int(vol) else vol,
            "side": 4 if side == "LONG" else 2, "type": 5, "openType": int(p.get("openType") or 1),
            "positionId": p["positionId"]})
    for _ in range(4):
        time.sleep(0.6)
        if not [p for p in positions(symbol) if int(p.get("positionType", 0)) == kind]:
            return
    raise LiveError(f"close order for {symbol} sent but the position is still open; will retry")


def is_open(symbol, side):
    kind = 1 if side == "LONG" else 2
    return any(int(p.get("positionType", 0)) == kind for p in positions(symbol))


_fees = {}


def fee_rates(symbol):
    """Taker / maker rate for one contract: from your account if a key is set, else MEXC's public rate."""
    hit = _fees.get(symbol)
    if hit and time.time() - hit[0] < 120:
        return hit[1]
    out, err = None, None
    if KEY and SECRET:
        try:
            d = _request("GET", "/api/v1/private/account/tiered_fee_rate", {"symbol": symbol})
            def pick(*names):
                return next((float(d[n]) for n in names if d.get(n) is not None), None)
            t, m = pick("realTakerFee", "takerFee", "takerFeeRate"), pick("realMakerFee", "makerFee", "makerFeeRate")
            if t is not None and m is not None:
                out = {"taker": t, "maker": m, "source": "account"}
            else:
                err = "unexpected response from tiered_fee_rate"
        except LiveError as e:
            err = str(e)
    if out is None:
        spec = contract_spec(symbol)
        out = {"taker": float(spec["takerFeeRate"]), "maker": float(spec["makerFeeRate"]), "source": "public"}
        if err:
            out["account_error"] = err
    _fees[symbol] = (time.time(), out)
    return out
