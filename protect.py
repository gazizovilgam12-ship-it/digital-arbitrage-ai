from strategy import (place_conditional, cancel_order, get_open_orders,
                      round_price, _short)

SL_T = "STOP_MARKET"
TP_T = "TAKE_PROFIT_MARKET"
PRICE_TOL = 0.0005


def _cond(orders, pos_side):
    """Условные ордера по стороне позиции: {тип: [(orderId, stopPrice), ...]}."""
    res = {SL_T: [], TP_T: []}
    for o in orders:
        t = str(o.get("type", "")).upper()
        ps = str(o.get("positionSide", "")).upper()
        if t in res and ps == pos_side:
            try:
                sp = float(o.get("stopPrice") or 0)
            except Exception:
                sp = 0.0
            res[t].append((str(o.get("orderId")), sp))
    return res


def _near(a, b):
    return b > 0 and abs(a - b) / b <= PRICE_TOL


def _ensure(key, sec, mode, sym, pos_side, amt, kind, want, found, out):
    """Гарантирует один нужный ордер этого типа. True, если на бирже есть защита."""
    name = "стоп" if kind == SL_T else "тейк"
    keep = None
    for oid, sp in found:
        if _near(sp, want):
            keep = oid
            break
    if keep is not None:
        for oid, sp in found:
            if oid != keep:
                cancel_order(key, sec, sym, oid, mode)
        return True
    # Сначала ставим новый, и только потом убираем старые
    r = place_conditional(key, sec, sym, pos_side, amt, kind, want, mode)
    if r.get("code") != 0:
        out["warn"].append(f"{name} не поставлен: {_short(r)}")
        return len(found) > 0
    out["placed"].append(f"{name} {round_price(want)}")
    for oid, sp in found:
        cancel_order(key, sec, sym, oid, mode)
    return True


def sync_protection(key, sec, mode, sym, pos_side, amt, stop, take):
    """Приводит стоп и тейк на бирже к нужным ценам.
    Возвращает dict: ok (True/False/None), placed (что поставил), warn (проблемы).
    ok=None значит, что биржа не ответила и состояние неизвестно."""
    out = {"ok": None, "placed": [], "warn": []}
    orders, raw = get_open_orders(key, sec, sym, mode)
    if raw.get("code") != 0:
        out["warn"].append(f"не прочитал ордера: {_short(raw)}")
        return out
    found = _cond(orders, pos_side)
    sl_ok = _ensure(key, sec, mode, sym, pos_side, amt, SL_T, stop, found[SL_T], out)
    _ensure(key, sec, mode, sym, pos_side, amt, TP_T, take, found[TP_T], out)
    out["ok"] = sl_ok
    return out


def exchange_stop(key, sec, mode, sym, pos_side):
    """Цена стопа, который уже стоит на бирже (для подхвата после перезапуска).
    None, если стопа нет или биржа не ответила."""
    orders, raw = get_open_orders(key, sec, sym, mode)
    if raw.get("code") != 0:
        return None
    prices = [sp for oid, sp in _cond(orders, pos_side)[SL_T] if sp > 0]
    if not prices:
        return None
    return max(prices) if pos_side == "LONG" else min(prices)


def cancel_all_cond(key, sec, mode, sym):
    """Отменяет все стопы и тейки по монете.
    Возвращает список типов отменённых ордеров или None, если биржа не ответила."""
    orders, raw = get_open_orders(key, sec, sym, mode)
    if raw.get("code") != 0:
        return None
    gone = []
    for o in orders:
        t = str(o.get("type", "")).upper()
        if t in (SL_T, TP_T):
            r = cancel_order(key, sec, sym, o.get("orderId"), mode)
            if r.get("code") == 0:
                gone.append(t)
    return gone


# END protect.py
