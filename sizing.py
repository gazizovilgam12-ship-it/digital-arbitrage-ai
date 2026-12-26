import math
import time
from strategy import bingx_req

# Лимиты размера позиции. Бот их только читает.
RISK_PCT = 0.005           # риск на сделку: 0.5% эквити при срабатывании стопа
MAX_NOTIONAL_PCT = 0.30    # потолок: объём позиции не больше 30% эквити
SPECS_TTL = 6 * 3600       # обновлять данные биржи раз в 6 часов

_specs = {}                # symbol -> (знаков в объёме, минимальный объём)
_loaded_at = 0.0


def load_specs(mode):
    """Загружает шаги объёма с биржи. True, если данные получены."""
    global _loaded_at
    r = bingx_req("", "", "GET", "/openApi/swap/v2/quote/contracts", mode=mode)
    if r.get("code") != 0:
        print("sizing: контракты не загружены:", str(r.get("msg"))[:100])
        return False
    for c in r.get("data") or []:
        try:
            _specs[c["symbol"]] = (int(c["quantityPrecision"]),
                                   float(c.get("tradeMinQuantity") or 0))
        except Exception:
            continue
    _loaded_at = time.time()
    return bool(_specs)


def calc_qty(symbol, equity, price, sl_pct, fallback, mode):
    """Объём позиции. Возвращает (объём, пояснение).
    Объём 0 означает: вход пропустить.
    Если данных биржи нет, возвращает старый фиксированный объём."""
    if symbol not in _specs or time.time() - _loaded_at > SPECS_TTL:
        load_specs(mode)
    if symbol not in _specs or not equity or equity <= 0 or price <= 0 or sl_pct <= 0:
        return fallback, "фиксированный объём"
    prec, min_qty = _specs[symbol]
    by_risk = equity * RISK_PCT / (price * sl_pct)
    by_cap = equity * MAX_NOTIONAL_PCT / price
    raw = min(by_risk, by_cap)
    step = 10 ** -prec
    qty = round(math.floor(raw / step + 1e-9) * step, prec)
    if qty < min_qty or qty <= 0:
        return 0.0, "объём меньше минимума биржи"
    why = "потолок 30%" if by_cap < by_risk else "риск 0.5%"
    return qty, why


# END sizing.py
