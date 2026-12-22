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


# ======================================================================
# ЭТАП 2: стоп-лосс и тейк-профит на бирже (пока используются только
# тестовой командой, основной торговый цикл их не вызывает)
# ======================================================================

def round_price(p):
    """Грубое округление цены под шаг цены биржи."""
    p = float(p)
    if p >= 1000:
        return round(p, 1)
    if p >= 10:
        return round(p, 2)
    if p >= 1:
        return round(p, 3)
    return round(p, 5)


def _short(r):
    """Короткая строка с ответом биржи для показа в Telegram."""
    if not isinstance(r, dict):
        return str(r)[:150]
    return f"code={r.get('code')} msg={str(r.get('msg'))[:100]}"


def get_order_id(resp):
    """Достаёт orderId из ответа BingX (формат может отличаться)."""
    try:
        data = resp.get("data") or {}
        order = data.get("order") if isinstance(data.get("order"), dict) else data
        oid = order.get("orderId")
        return str(oid) if oid is not None else None
    except Exception:
        return None


def get_leverage(api_key, secret_key, symbol, mode="DEMO"):
    """Плечо по монете. Возвращает dict ответа биржи."""
    return bingx_req(api_key, secret_key, "GET", "/openApi/swap/v2/trade/leverage",
                     {"symbol": symbol}, signed=True, mode=mode)


def place_conditional(api_key, secret_key, symbol, pos_side, qty, order_type, stop_price, mode="DEMO"):
    """Условный ордер на закрытие позиции.
    pos_side: LONG или SHORT (сторона открытой позиции).
    order_type: STOP_MARKET (стоп-лосс) или TAKE_PROFIT_MARKET (тейк-профит).
    Для закрытия сторона ордера противоположна позиции."""
    close_side = "SELL" if pos_side == "LONG" else "BUY"
    params = {
        "symbol": symbol,
        "side": close_side,
        "positionSide": pos_side,
        "type": order_type,
        "quantity": qty,
        "stopPrice": round_price(stop_price),
        "workingType": "MARK_PRICE",
    }
    return bingx_req(api_key, secret_key, "POST", "/openApi/swap/v2/trade/order",
                     params, signed=True, mode=mode)


def cancel_order(api_key, secret_key, symbol, order_id, mode="DEMO"):
    return bingx_req(api_key, secret_key, "DELETE", "/openApi/swap/v2/trade/order",
                     {"symbol": symbol, "orderId": order_id}, signed=True, mode=mode)


def get_open_orders(api_key, secret_key, symbol, mode="DEMO"):
    """Список активных ордеров по монете. Возвращает (список, ответ биржи)."""
    r = bingx_req(api_key, secret_key, "GET", "/openApi/swap/v2/trade/openOrders",
                  {"symbol": symbol}, signed=True, mode=mode)
    orders = []
    try:
        data = r.get("data") or {}
        orders = data.get("orders") or []
    except Exception:
        pass
    return orders, r


def run_exchange_test(api_key, secret_key, symbol, qty, mode="DEMO"):
    """Тест: открыть маленький LONG, поставить на бирже стоп и тейк,
    проверить, что ордера видны, потом всё отменить и закрыть позицию.
    Возвращает список строк для Telegram. На REAL не работает."""
    log = []
    if mode.upper() == "REAL":
        return ["⛔ Тест разрешён только на DEMO."]

    pos_open = False
    ids = []
    try:
        lev = get_leverage(api_key, secret_key, symbol, mode)
        log.append(f"1) Плечо: {_short(lev)}")
        try:
            d = lev.get("data") or {}
            log.append(f"   long={d.get('longLeverage')} short={d.get('shortLeverage')}")
        except Exception:
            pass

        price, _, _, _, _ = calc_indicators(symbol, mode)
        log.append(f"2) Цена: {price}")

        r = bingx_req(api_key, secret_key, "POST", "/openApi/swap/v2/trade/order",
                      {"symbol": symbol, "side": "BUY", "positionSide": "LONG",
                       "type": "MARKET", "quantity": qty}, signed=True, mode=mode)
        log.append(f"3) Вход LONG {qty}: {_short(r)}")
        if r.get("code") != 0:
            log.append("Остановлено: вход не удался.")
            return log
        pos_open = True
        time.sleep(2)

        sl_price = price * 0.99
        tp_price = price * 1.02
        r_sl = place_conditional(api_key, secret_key, symbol, "LONG", qty,
                                 "STOP_MARKET", sl_price, mode)
        log.append(f"4) Стоп {round_price(sl_price)}: {_short(r_sl)}")
        oid = get_order_id(r_sl)
        if oid:
            ids.append(oid)

        r_tp = place_conditional(api_key, secret_key, symbol, "LONG", qty,
                                 "TAKE_PROFIT_MARKET", tp_price, mode)
        log.append(f"5) Тейк {round_price(tp_price)}: {_short(r_tp)}")
        oid = get_order_id(r_tp)
        if oid:
            ids.append(oid)

        time.sleep(1)
        orders, r_oo = get_open_orders(api_key, secret_key, symbol, mode)
        log.append(f"6) Активных ордеров на бирже: {len(orders)} ({_short(r_oo)})")
        for o in orders[:5]:
            log.append(f"   • {o.get('type')} {o.get('side')}/{o.get('positionSide')} "
                       f"stop={o.get('stopPrice')} qty={o.get('origQty', o.get('quantity'))}")
    except Exception as e:
        log.append(f"⚠️ Ошибка теста: {type(e).__name__}: {str(e)[:150]}")
    finally:
        # Уборка: отменяем условные ордера и закрываем тестовую позицию
        for oid in ids:
            try:
                rc = cancel_order(api_key, secret_key, symbol, oid, mode)
                log.append(f"7) Отмена ордера {oid}: {_short(rc)}")
            except Exception as e:
                log.append(f"7) Отмена {oid} не удалась: {type(e).__name__}")
        if pos_open:
            try:
                rc = bingx_req(api_key, secret_key, "POST", "/openApi/swap/v2/trade/order",
                               {"symbol": symbol, "side": "SELL", "positionSide": "LONG",
                                "type": "MARKET", "quantity": qty}, signed=True, mode=mode)
                log.append(f"8) Закрытие позиции: {_short(rc)}")
            except Exception as e:
                log.append(f"8) ⚠️ Закрыть не удалось: {type(e).__name__}. Проверь позицию вручную!")
    return log
