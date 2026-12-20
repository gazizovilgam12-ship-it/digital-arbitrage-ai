import time
import hmac
import hashlib
import requests

def get_base_url(mode="DEMO"):
    if mode.upper() == "REAL":
        return "".join(["https", "://", "open-api", ".", "bingx", ".", "com"])
    return "".join(["https", "://", "open-api-vst", ".", "bingx", ".", "com"])

def bingx_req(api_key, secret_key, method, path, params=None, signed=False, mode="DEMO"):
    params = params or {}
    base = get_base_url(mode)
    headers = {"X-BX-APIKEY": api_key}
    if signed:
        params["timestamp"] = int(time.time() * 1000)
        qs = "&".join(f"{k}={params[k]}" for k in sorted(params.keys()))
        sig = hmac.new(secret_key.encode(), qs.encode(), hashlib.sha256).hexdigest()
        url = f"{base}{path}?{qs}&signature={sig}"
    else:
        qs = "&".join(f"{k}={params[k]}" for k in params)
        url = f"{base}{path}?{qs}" if qs else f"{base}{path}"
    return requests.request(method, url, headers=headers, timeout=10).json()

def calc_indicators(symbol, mode="DEMO"):
    data = bingx_req("", "", "GET", "/openApi/swap/v2/quote/klines", {"symbol": symbol, "interval": "15m", "limit": 65}, mode=mode)
    if data.get("code") != 0 or not data.get("data"):
        raise Exception(data.get("msg", "Ошибка графика"))
    candles = sorted(data["data"], key=lambda x: int(x["time"]))
    closes = [float(c["close"]) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    price = closes[-1]

    # EMA-50 (фильтр тренда)
    k = 2 / 51
    ema = closes[0]
    for c in closes[1:]:
        ema = c * k + ema * (1 - k)

    # RSI-14 (сила движения)
    deltas = [closes[i] - closes[i - 1] for i in range(-14, 0)]
    gains = sum(d for d in deltas if d > 0) / 14
    losses = sum(-d for d in deltas if d < 0) / 14
    rsi = 100.0 if losses == 0 else 100.0 - (100.0 / (1.0 + gains / losses))

    # ATR-14 в процентах (фильтр активности рынка)
    tr_list = []
    for i in range(-14, 0):
        tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        tr_list.append(tr)
    atr_pct = (sum(tr_list) / 14) / price * 100.0

    trend = "UP" if price > ema else "DOWN"
    return price, ema, rsi, atr_pct, trend
