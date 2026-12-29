import time
import datetime
from strategy import bingx_req, get_open_orders
from protect import (exchange_stop, cancel_all_cond,
                     SL_T, TP_T)
import db

FEE_RATE = 0.0005        # комиссия за сторону (0.05%)
COOLDOWN_SEC = 45 * 60   # пауза по монете после сделки
MIN_HOLD_SEC = 120       # первые 2 минуты не закрывать
PENDING_EVERY = 180      # как часто уточнять PnL
PENDING_MAX_AGE = 24 * 3600
FEE_TYPES = ("TRADING_FEE", "COMMISSION")
POS_KEYS = ('side', 'entry_price', 'stop', 'take',
            'be', 'opened_ts', 'amt')
_alerts = {}
_pending_last = 0.0
_pending_loaded = False
_saved = {}              # что уже лежит в базе
_restored = False


def clean(t):
    """Убирает символы, ломающие Markdown в Telegram."""
    s = str(t).replace("_", " ").replace("*", "")
    return s.replace("`", "'")[:200]


def alert(send_fn, key, text, every=1800):
    """Предупреждение не чаще раза в every секунд."""
    now = time.time()
    if now - _alerts.get(key, 0) >= every:
        _alerts[key] = now
        send_fn("⚠️ " + text)


def msk_now():
    now = datetime.datetime.now(datetime.timezone.utc)
    return now + datetime.timedelta(hours=3)


def calc_pnl(side, ep, px, amt):
    if side == "LONG":
        gross = (px - ep) * amt
    else:
        gross = (ep - px) * amt
    return gross - (ep + px) * amt * FEE_RATE


def exchange_pnl(key, sec, mode, sym,
                 opened_ts, closed_ts=None):
    """PnL по истории BingX (одна попытка, без пауз).
    None, если данных нет или они неполные."""
    if not opened_ts:
        return None
    start = int((opened_ts - 60) * 1000)
    end = int(((closed_ts or time.time()) + 300) * 1000)
    try:
        r = bingx_req(
            key, sec, "GET",
            "/openApi/swap/v2/user/income",
            {"symbol": sym, "startTime": start,
             "endTime": end, "limit": 100},
            signed=True, mode=mode)
        if r.get("code") != 0:
            print("income:", r.get("code"),
                  str(r.get("msg"))[:100], flush=True)
            return None
        total, closes, fees = 0.0, 0, 0
        for i in r.get("data") or []:
            t_ms = int(i.get("time", 0))
            if i.get("symbol") != sym:
                continue
            if t_ms < start or t_ms > end:
                continue
            t = str(i.get("incomeType", "")).upper()
            if t == "REALIZED_PNL":
                closes += 1
            elif t in FEE_TYPES:
                fees += 1
            elif t != "FUNDING_FEE":
                continue
            total += float(i.get("income", 0) or 0)
        if closes >= 1 and fees >= 2:
            return total
        print(f"income {sym}: closes={closes} "
              f"fees={fees}", flush=True)
    except Exception as e:
        print("income:", type(e).__name__, flush=True)
    return None


def levels(side, ep, sl_pct, tp_pct):
    """Возвращает (стоп, тейк) от цены входа."""
    if side == "LONG":
        return ep * (1 - sl_pct), ep * (1 + tp_pct)
    return ep * (1 + sl_pct), ep * (1 - tp_pct)


def _count(state, kind, step):
    """Меняет счётчик тейков, безубытков или стопов."""
    if kind == 'tp':
        name = 'wins'
    elif kind == 'be':
        name = 'be_count'
    else:
        name = 'losses'
    state[name] = state.get(name, 0) + step


def record_trade(state, lbl, pnl, kind="",
                 sym=None, opened_ts=0, extra=None):
    """kind: 'tp', 'be', 'sl'. Победа только tp.
    sym и opened_ts передают, если pnl это оценка:
    тогда сделка будет уточнена по BingX.
    extra: как потом перепроверить тип сделки."""
    now = time.time()
    streak_before = state.get('loss_streak', 0)
    state['trades_count'] += 1
    state['daily_trades'] += 1
    state['total_profit'] += pnl
    state['daily_profit'] += pnl
    coins = state['coin_stats']
    coins[lbl] = coins.get(lbl, 0.0) + pnl
    _count(state, kind, 1)
    state['loss_streak'] = (
        streak_before + 1 if pnl < 0 else 0)
    state['last_trade_ts'] = now
    state['peak_profit'] = max(
        state.get('peak_profit', 0.0),
        state['total_profit'])
    uid, item = None, None
    if sym and opened_ts:
        uid = f"{sym}-{int(now * 1000)}"
        item = {'sym': sym, 'label': lbl,
                'opened': opened_ts, 'closed': now,
                'guess': pnl, 'kind': kind,
                'streak_before': streak_before}
        item.update(extra or {})
        state.setdefault('pending_trades', {})[uid] = item
    try:
        db.save_trade(lbl, pnl, kind, uid, item)
        if sym:
            # позиция закрыта, забываем её сразу
            db.delete_position(sym)
            _saved.pop(sym, None)
    except Exception as e:
        print("record_trade db:", e)


def _final_kind(item, real):
    """Тип сделки по точному PnL.
    Меняется, только если раньше он был угадан."""
    if item.get('manual'):
        return "sl" if real < 0 else "be"
    line = item.get('tp_line')
    if line is None:
        return item.get('kind')
    if real > line:
        return "tp"
    return "be" if item.get('was_be') else "sl"


def _apply_real(state, item, real):
    """Заменяет оценку на точный PnL в статистике.
    Возвращает тип сделки."""
    diff = real - item['guess']
    lbl = item['label']
    state['total_profit'] += diff
    coins = state['coin_stats']
    coins[lbl] = coins.get(lbl, 0.0) + diff
    if item['closed'] >= db._day_start():
        state['daily_profit'] += diff
    # серию стопов меняем, только если сделка последняя
    last = state.get('last_trade_ts', 0)
    if abs(last - item['closed']) < 5:
        state['loss_streak'] = (
            item['streak_before'] + 1 if real < 0 else 0)
    state['peak_profit'] = max(
        state.get('peak_profit', 0.0),
        state['total_profit'])
    old = item.get('kind')
    new = _final_kind(item, real)
    if old and new != old:
        _count(state, old, -1)
        _count(state, new, 1)
    return new


def check_pending(state, key, sec, mode):
    """Уточняет оценки по истории BingX."""
    global _pending_last, _pending_loaded
    now = time.time()
    if now - _pending_last < PENDING_EVERY:
        return
    _pending_last = now
    items = state.setdefault('pending_trades', {})
    if not _pending_loaded:
        saved = db.load_pending()
        if saved is not None:
            for uid, item in saved.items():
                items.setdefault(uid, item)
            _pending_loaded = True
    msgs = state.setdefault('pending_msgs', [])
    unit = state.get('unit', 'VST')
    names = {"tp": "тейк", "be": "безубыток",
             "sl": "стоп"}
    for uid, item in list(items.items()):
        try:
            if now - item['closed'] < 60:
                continue
            real = exchange_pnl(
                key, sec, mode, item['sym'],
                item['opened'], item['closed'])
            lbl = item['label']
            if real is not None:
                kind = _apply_real(state, item, real)
                db.resolve_trade(uid, real, kind)
                items.pop(uid, None)
                note = ""
                if (not item.get('manual')
                        and kind != item.get('kind')):
                    note = f"\nИсход: {names.get(kind)}"
                msgs.append(
                    f"✅ Уточнено по BingX `{lbl}`: "
                    f"`{real:+.2f} {unit}` "
                    f"(оценка была {item['guess']:+.2f})"
                    f"{note}")
            elif now - item['closed'] > PENDING_MAX_AGE:
                db.drop_pending(uid)
                items.pop(uid, None)
                msgs.append(
                    f"ℹ️ {lbl}: BingX не дал данных "
                    f"за сутки, осталась оценка "
                    f"`{item['guess']:+.2f} {unit}`")
        except Exception as e:
            print("pending:", type(e).__name__,
                  str(e)[:100], flush=True)


def _restore(state, coins):
    """Один раз после запуска достаёт позиции из базы."""
    global _restored
    if _restored:
        return
    saved = db.load_positions()
    if saved is None:
        return
    _restored = True
    for sym, data in saved.items():
        if sym not in coins:
            continue
        _saved[sym] = data
        pos = state['positions'][sym]
        if not pos['in_position']:
            pos.update(data)
            pos.update({'in_position': True,
                        'prot': False, 'prot_fail': 0})
        elif (pos['side'] == data.get('side')
                and not pos.get('opened_ts')):
            pos['opened_ts'] = data.get('opened_ts', 0)


def _persist(state, coins):
    """Сохраняет в базу изменения открытых позиций."""
    for sym in coins:
        pos = state['positions'][sym]
        if pos['in_position']:
            if not pos.get('opened_ts'):
                continue
            data = {k: pos.get(k) for k in POS_KEYS}
            if _saved.get(sym) != data:
                _saved[sym] = data
                db.save_position(sym, data)
        elif sym in _saved:
            _saved.pop(sym)
            db.delete_position(sym)


def adopt(state, sym, side, ep, key, sec, mode,
          sl_pct, amt=0.0):
    """Подхватывает позицию с биржи.
    Если там уже стоит стоп, берёт его."""
    stop, take = levels(
        side, ep, sl_pct, state.get('tp_pct', 0.016))
    be = False
    xs = exchange_stop(key, sec, mode, sym, side)
    if xs:
        stop = xs
        be = (xs >= ep) if side == "LONG" else (xs <= ep)
    state['positions'][sym].update({
        'in_position': True, 'side': side,
        'entry_price': ep, 'stop': stop,
        'take': take, 'be': be, 'opened_ts': 0,
        'prot': False, 'prot_fail': 0, 'amt': amt})


def closed_outside(state, coins, sym, key, sec, mode):
    """Позиция исчезла с биржи. Стоп или тейк:
    1) остался один ордер: сработал второй;
    2) нет ни одного: ближайший к цене уровень;
    3) остались оба: закрыто вручную или ликвидация.
    False, если биржа не ответила."""
    c = coins[sym]
    lbl = c['label']
    pos = state['positions'][sym]
    amt = pos.get('amt') or c['amount']
    side, ep = pos['side'], pos['entry_price']
    orders, raw = get_open_orders(key, sec, sym, mode)
    if raw.get("code") != 0:
        return False
    kinds = {str(o.get("type", "")).upper()
             for o in orders
             if str(o.get("positionSide", "")).upper()
             == side}
    px, how, est = None, "", False
    stop, take = pos.get('stop'), pos.get('take')
    last = pos.get('last_price') or 0
    if SL_T in kinds and TP_T not in kinds:
        px, how = take, "tp"
    elif TP_T in kinds and SL_T not in kinds:
        px, how = stop, "sl"
    elif not kinds and stop and take:
        est = True
        # после перезапуска цены нет: считаем стопом
        if last > 0 and abs(last - take) < abs(last - stop):
            px, how = take, "tp"
        else:
            px, how = stop, "sl"
    was_be = pos['be']
    opened = pos.get('opened_ts', 0)
    real = exchange_pnl(key, sec, mode, sym, opened)
    left = cancel_all_cond(key, sec, mode, sym)
    pos.update({
        'in_position': False, 'side': None,
        'entry_price': 0.0, 'be': False,
        'prot': False, 'prot_fail': 0,
        'need_cleanup': left is None, 'amt': 0.0,
        'cooldown_until': time.time() + COOLDOWN_SEC})
    msgs = state.setdefault('pending_msgs', [])
    unit = state.get('unit', 'VST')
    # если точных данных нет, уточним позже
    wait_sym = sym if real is None else None
    later = ", уточню по BingX" if opened else ""
    if px and ep > 0:
        guess = calc_pnl(side, ep, px, amt)
        pnl = guess if real is None else real
        extra = None
        if est and take:
            half = calc_pnl(side, ep, take, amt) / 2
            extra = {'tp_line': half, 'was_be': was_be}
            if real is not None:
                how = "tp" if real > half else "sl"
        if how == "tp":
            kind = "tp"
        else:
            kind = "be" if was_be else "sl"
        record_trade(state, lbl, pnl, kind,
                     wait_sym, opened, extra)
        if how == "tp":
            title = "💰 *ТЕЙК (на бирже)*"
        elif was_be:
            title = "🛡 *БЕЗУБЫТОК-ВЫХОД (на бирже)*"
        else:
            title = "🛑 *СТОП (на бирже)*"
        if real is not None:
            note = f"по данным BingX; оценка {guess:+.2f}"
        elif est:
            note = "оценка по уровню" + later
        else:
            note = "оценка по цене ордера" + later
        msgs.append(f"{title} {side} `{lbl}`: "
                    f"`{pnl:+.2f} {unit}` ({note})")
        return True
    pnl = real
    if pnl is None and last > 0 and ep > 0:
        pnl = calc_pnl(side, ep, last, amt)
    if pnl is None:
        msgs.append(
            f"ℹ️ Позиция {lbl} закрыта вне бота. "
            f"В статистику не попала, смотри BingX.")
        return True
    record_trade(state, lbl, pnl,
                 "sl" if pnl < 0 else "be",
                 wait_sym, opened, {'manual': True})
    if real is not None:
        note = "по данным BingX"
    else:
        note = "оценка по последней цене" + later
    msgs.append(f"ℹ️ Позиция {lbl} закрыта вне бота: "
                f"`{pnl:+.2f} {unit}` ({note})")
    return True


def sync_positions(state, coins, key, sec, mode, sl_pct):
    state['sync_ok'] = False
    try:
        d = bingx_req(
            key, sec, "GET",
            "/openApi/swap/v2/user/positions",
            signed=True, mode=mode)
        if d.get("code") != 0:
            return
        active = {}
        for i in d.get("data") or []:
            sym = i.get("symbol")
            raw = float(i.get("positionAmt", 0) or 0)
            if sym not in coins or abs(raw) <= 0:
                continue
            ps = str(i.get("positionSide", "")).upper()
            if ps in ("LONG", "SHORT"):
                side = ps
            else:
                side = "LONG" if raw > 0 else "SHORT"
            price = float(i.get("avgPrice", 0) or 0)
            active[sym] = (side, price, abs(raw))

        _restore(state, coins)

        for sym in coins:
            pos = state['positions'][sym]
            if sym in active:
                side, ep, amt = active[sym]
                if (not pos['in_position']
                        or pos['side'] != side):
                    adopt(state, sym, side, ep,
                          key, sec, mode, sl_pct, amt)
                else:
                    pos['amt'] = amt
            elif pos['in_position']:
                age = time.time() - pos.get('opened_ts', 0)
                if age < MIN_HOLD_SEC:
                    continue
                closed_outside(state, coins, sym,
                               key, sec, mode)
        _persist(state, coins)
        state['sync_ok'] = True
    except Exception as e:
        print("Sync:", e)


# END positions.py
