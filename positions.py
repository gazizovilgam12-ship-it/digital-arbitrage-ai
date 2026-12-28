import time
import datetime
from strategy import bingx_req, get_open_orders
from protect import exchange_stop, cancel_all_cond, SL_T, TP_T
import db

FEE_RATE = 0.0005            # оценка комиссии за одну сторону (0.05%)
COOLDOWN_SEC = 45 * 60       # пауза по монете после закрытия сделки
MIN_HOLD_SEC = 120           # не считать позицию закрытой в первые 2 минуты
FEE_TYPES = ("TRADING_FEE", "COMMISSION")
_alerts = {}


def clean(t):
    """Убирает символы, ломающие Markdown в Telegram."""
    return str(t).replace("_", " ").replace("*", "").replace("`", "'")[:200]


def alert(send_fn, key, text, every=1800):
    """Предупреждение не чаще чем раз в every секунд для одного key."""
    now = time.time()
    if now - _alerts.get(key, 0) >= every:
        _alerts[key] = now
        send_fn("⚠️ " + text)


def msk_now():
    return datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=3)


def calc_pnl(side, ep, px, amt):
    gross = (px - ep) * amt if side == "LONG" else (ep - px) * amt
    return gross - (ep + px) * amt * FEE_RATE


def exchange_pnl(key, sec, mode, sym, opened_ts):
    """PnL сделки по истории BingX: результат + комиссии + фандинг.
    None, если данных нет или они неполные."""
    if not opened_ts:
        return None
    start = int((opened_ts - 60) * 1000)
    waits = (5, 10, 20)      # BingX может записать сделку в историю не сразу
    for attempt in range(len(waits) + 1):
        try:
            r = bingx_req(key, sec, "GET", "/openApi/swap/v2/user/income",
                          {"symbol": sym, "startTime": start, "limit": 100},
                          signed=True, mode=mode)
            total, closes, fees = 0.0, 0, 0
            if r.get("code") == 0:
                for i in r.get("data") or []:
                    if i.get("symbol") != sym or int(i.get("time", 0)) < start:
                        continue
                    t = str(i.get("incomeType", "")).upper()
                    if t == "REALIZED_PNL":
                        closes += 1
                    elif t in FEE_TYPES:
                        fees += 1
                    elif t != "FUNDING_FEE":
                        continue
                    total += float(i.get("income", 0) or 0)
            else:
                print("income:", r.get("code"), str(r.get("msg"))[:100], flush=True)
            if closes >= 1 and fees >= 2:
                return total
            print(f"income {sym}: closes={closes} fees={fees} try={attempt + 1}", flush=True)
        except Exception as e:
            print("income:", type(e).__name__, flush=True)
        if attempt < len(waits):
            time.sleep(waits[attempt])
    return None


def levels(side, ep, sl_pct, tp_pct):
    """Возвращает (стоп, тейк) от цены входа."""
    if side == "LONG":
        return ep * (1 - sl_pct), ep * (1 + tp_pct)
    return ep * (1 + sl_pct), ep * (1 - tp_pct)


def record_trade(state, lbl, pnl, kind=""):
    """kind: 'tp' (тейк), 'be' (безубыток), 'sl' (стоп). Победа только tp."""
    state['trades_count'] += 1
    state['daily_trades'] += 1
    state['total_profit'] += pnl
    state['daily_profit'] += pnl
    state['coin_stats'][lbl] = state['coin_stats'].get(lbl, 0.0) + pnl
    if kind == 'tp':
        state['wins'] += 1
    elif kind == 'be':
        state['be_count'] = state.get('be_count', 0) + 1
    else:
        state['losses'] += 1
    if pnl < 0:
        state['loss_streak'] = state.get('loss_streak', 0) + 1
    else:
        state['loss_streak'] = 0
    state['last_trade_ts'] = time.time()
    state['peak_profit'] = max(state.get('peak_profit', 0.0), state['total_profit'])
    try:
        db.save_trade(lbl, pnl, kind)
    except Exception as e:
        print("record_trade db:", e)


def adopt(state, sym, side, ep, key, sec, mode, sl_pct, amt=0.0):
    """Подхватывает позицию, найденную на бирже. Если там уже стоит стоп, берёт его.
    amt: объём позиции с биржи (положительный)."""
    stop, take = levels(side, ep, sl_pct, state.get('tp_pct', 0.016))
    be = False
    xs = exchange_stop(key, sec, mode, sym, side)
    if xs:
        stop = xs
        be = (xs >= ep) if side == "LONG" else (xs <= ep)
    state['positions'][sym].update({
        'in_position': True, 'side': side, 'entry_price': ep, 'stop': stop,
        'take': take, 'be': be, 'opened_ts': 0, 'prot': False, 'prot_fail': 0,
        'amt': amt})


def closed_outside(state, coins, sym, key, sec, mode):
    """Позиция исчезла с биржи. Определяет, был ли это стоп или тейк.
    1) остался только один из ордеров: сработал второй;
    2) не осталось ни одного: берём ближайший к последней цене уровень (оценка);
    3) остались оба: закрыто вручную или ликвидация.
    PnL берётся из истории BingX, а если её нет, оценивается.
    Возвращает False, если биржа не ответила (повторим в следующем цикле)."""
    c = coins[sym]
    lbl = c['label']
    pos = state['positions'][sym]
    amt = pos.get('amt') or c['amount']
    side, ep = pos['side'], pos['entry_price']
    orders, raw = get_open_orders(key, sec, sym, mode)
    if raw.get("code") != 0:
        return False
    kinds = {str(o.get("type", "")).upper() for o in orders
             if str(o.get("positionSide", "")).upper() == side}
    px, how, est = None, "", False
    stop, take = pos.get('stop'), pos.get('take')
    if SL_T in kinds and TP_T not in kinds:
        px, how = take, "tp"
    elif TP_T in kinds and SL_T not in kinds:
        px, how = stop, "sl"
    elif not kinds:
        last = pos.get('last_price') or 0
        if last > 0 and stop and take:
            est = True
            if abs(last - take) < abs(last - stop):
                px, how = take, "tp"
            else:
                px, how = stop, "sl"
    was_be = pos['be']
    real = exchange_pnl(key, sec, mode, sym, pos.get('opened_ts', 0))
    left = cancel_all_cond(key, sec, mode, sym)
    pos.update({'in_position': False, 'side': None, 'entry_price': 0.0, 'be': False,
                'prot': False, 'prot_fail': 0, 'need_cleanup': left is None,
                'amt': 0.0,
                'cooldown_until': time.time() + COOLDOWN_SEC})
    msgs = state.setdefault('pending_msgs', [])
    unit = state.get('unit', 'VST')
    if px and ep > 0:
        guess = calc_pnl(side, ep, px, amt)
        pnl = guess if real is None else real
        # Если уровень только угадан, уточняем исход по реальному результату
        if est and real is not None and take:
            how = "tp" if real > calc_pnl(side, ep, take, amt) / 2 else "sl"
        kind = "tp" if how == "tp" else ("be" if was_be else "sl")
        record_trade(state, lbl, pnl, kind)
        if how == "tp":
            title = "💰 *ТЕЙК (на бирже)*"
        elif was_be:
            title = "🛡 *БЕЗУБЫТОК-ВЫХОД (на бирже)*"
        else:
            title = "🛑 *СТОП (на бирже)*"
        if real is not None:
            note = f"по данным BingX; оценка была {guess:+.2f}"
        elif est:
            note = "оценка по ближайшему уровню"
        else:
            note = "оценка по цене ордера"
        msgs.append(f"{title} {side} `{lbl}`: `{pnl:+.2f} {unit}` ({note})")
    elif real is not None:
        record_trade(state, lbl, real, "sl" if real < 0 else "be")
        msgs.append(f"ℹ️ Позиция {lbl} закрыта вне бота: `{real:+.2f} {unit}` "
                    f"(по данным BingX, учтено в статистике).")
    else:
        msgs.append(f"ℹ️ Позиция {lbl} закрылась на бирже вне бота (вручную или ликвидация). "
                    f"В статистику бота эта сделка не попала, смотри историю BingX.")
    return True


def sync_positions(state, coins, key, sec, mode, sl_pct):
    state['sync_ok'] = False
    try:
        d = bingx_req(key, sec, "GET", "/openApi/swap/v2/user/positions", signed=True, mode=mode)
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
            active[sym] = (side, float(i.get("avgPrice", 0) or 0), abs(raw))

        for sym in coins:
            pos = state['positions'][sym]
            if sym in active:
                side, ep, amt = active[sym]
                if not pos['in_position'] or pos['side'] != side:
                    adopt(state, sym, side, ep, key, sec, mode, sl_pct, amt)
                else:
                    pos['amt'] = amt
            elif pos['in_position']:
                if time.time() - pos.get('opened_ts', 0) < MIN_HOLD_SEC:
                    continue
                closed_outside(state, coins, sym, key, sec, mode)
        state['sync_ok'] = True
    except Exception as e:
        print("Sync:", e)


# END positions.py
