import time
import hmac
import hashlib
import requests

BASE_URL = "".join(["https", "://", "open-api-vst", ".", "bingx", ".", "com"])

def bingx_req(api_key, secret_key, method, path, params=None, signed=False):
    params = params or {}
    headers = {"X-BX-APIKEY": api_key}
    if signed:
        params["timestamp"] = int(time.time() * 1000)
        qs = "&".join(f"{k}={params[k]}" for k in sorted(params.keys()))
        sig = hmac.new(secret_key.encode(), qs.encode(), hashlib.sha256).hexdigest()
        url = f"{BASE_URL}{path}?{qs}&signature={sig}"
    else:
        qs = "&".join(f"{k}={params[k]}" for k in params)
        url = f"{BASE_URL}{path}?{qs}" if qs else f"{BASE_URL}{path}"
    return requests.request(method, url, headers=headers, timeout=10).json()

def calc_ema_rsi(symbol):
    data = bingx_req("", "", "GET", "/openApi/swap/v2/quote/klines", {"symbol": symbol, "interval": "15m", "limit": 65})
    if data.get("code") != 0 or not data.get("data"):
        raise Exception(data.get("msg", "Ошибка графика"))
    candles = sorted(data["data"], key=lambda x: int(x["time"]))
    closes = [float(c["close"]) for c in candles]
    price = closes[-1]

    k = 2 / 51
    ema = closes[0]
    for c in closes[1:]:
        ema = c * k + ema * (1 - k)

    deltas = [closes[i] - closes[i - 1] for i in range(-14, 0)]
    gains = sum(d for d in deltas if d > 0) / 14
    losses = sum(-d for d in deltas if d < 0) / 14
    rsi = 100.0 if losses == 0 else 100.0 - (100.0 / (1.0 + gains / losses))
    trend = "UP" if price > ema else "DOWN"
    return price, ema, rsi, trend
