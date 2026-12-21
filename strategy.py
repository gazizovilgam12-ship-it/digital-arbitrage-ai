import time
import hmac
import hashlib
import requests

TF_MS = 15 * 60 * 1000      # длина свечи 15m в миллисекундах
EMA_PERIOD = 50
RSI_PERIOD = 14
ATR_PERIOD = 14
FLAT_BAND = 0.001           # нейтральная зона вокруг EMA: ±0.1%


def get_base_url(mode="DEMO"):
    if mode.upper() == "REAL":
        return "".join(["https", "://", "open-api", ".", "bingx", ".", "com"])
    return "".join(["https", "://", "open-api-vst", ".", "bingx", ".", "com"])


def bingx_req(api_key, secret_key, method, path, params=None, signed=False, mode="DEMO"):
    """Запрос к BingX. Всегда возвращает dict.
    При сбое сети или странном ответе: {"code": -1, "msg": "..."}.
    GET повторяется до 3 раз, POST (ордера) никогда не повторяется."""
    params = dict(params or {})
    base = get_base_url(mode)
    headers = {"X-BX-APIKEY": api_key}
    attempts = 3 if method.upper() == "GET" else 1
    last_err = "unknown"
    for i in range(attempts):
        try:
            p = dict(params)
            if signed:
                p["timestamp"] = int(time.time() * 1000)
                p["recvWindow"] = 10000
                qs = "&".join(f"{k}={p[k]}" for k in sorted(p.keys()))
                sig = hmac.new(secret_key.encode(), qs.encode(), hashlib.sha256).hexdigest()
                url = f"{base}{path}?{qs}&signature={sig}"
            else:
                qs = "&".join(f"{k}={p[k]}" for k in p)
                url = f"{base}{path}?{qs}" if qs else f"{base}{path}"
            resp = requests.request(method, url, headers=headers, timeout=10)
            return resp.json()
        except Exception as e:
            last_err = type(e).__name__
            if i < attempts - 1:
                time.sleep(1 + i)
    return {"code": -1, "msg": f"Нет ответа от биржи ({last_err})"}


def _ema(values, period):
    k = 2 / (period + 1)
    ema = values[0]
    for v in values[1:]:
        ema = v * k + ema * (1 - k)
    return ema


def _rsi_wilder(closes, period=14):
    if len(closes) <= period:
        raise Exception("Мало данных для RSI")
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    avg_gain = sum(d for d in deltas[:period] if d > 0) / period
    avg_loss = sum(-d for d in deltas[:period] if d < 0) / period
    for d in deltas[period:]:
        gain = d if d > 0 else 0.0
        loss = -d if d < 0 else 0.0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_loss == 0:
        return 100.0
    return 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))


def calc_indicators(symbol, mode="DEMO"):
    """Возвращает: (текущая цена, EMA, RSI, ATR в %, тренд UP/DOWN/FLAT).
    Индикаторы считаются только по ЗАКРЫТЫМ свечам 15m."""
    data = bingx_req("", "", "GET", "/openApi/swap/v2/quote/klines",
                     {"symbol": symbol, "interval": "15m", "limit": 300}, mode=mode)
    if data.get("code") != 0 or not data.get("data"):
        raise Exception(data.get("msg", "Ошибка графика"))

    candles = sorted(data["data"], key=lambda x: int(x["time"]))
    if len(candles) < 100:
        raise Exception("Мало свечей для расчёта")

    price = float(candles[-1]["close"])  # живая цена

    # Последняя свеча может быть ещё не закрыта, тогда её не используем
    now_ms = int(time.time() * 1000)
    if int(candles[-1]["time"]) + TF_MS > now_ms:
        closed = candles[:-1]
    else:
        closed = candles

    closes = [float(c["close"]) for c in closed]
    highs = [float(c["high"]) for c in closed]
    lows = [float(c["low"]) for c in closed]
    last_close = closes[-1]

    ema = _ema(closes, EMA_PERIOD)
    rsi = _rsi_wilder(closes, RSI_PERIOD)

    tr_list = []
    for i in range(-ATR_PERIOD, 0):
        tr = max(highs[i] - lows[i],
                 abs(highs[i] - closes[i - 1]),
                 abs(lows[i] - closes[i - 1]))
        tr_list.append(tr)
    atr_pct = (sum(tr_list) / ATR_PERIOD) / last_close * 100.0

    if last_close > ema * (1 + FLAT_BAND):
        trend = "UP"
    elif last_close < ema * (1 - FLAT_BAND):
        trend = "DOWN"
    else:
        trend = "FLAT"

    return price, ema, rsi, atr_pct, trend
