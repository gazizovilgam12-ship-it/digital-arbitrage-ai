import time
import datetime
from strategy import bingx_req, calc_indicators

FEE_RATE = 0.0005            # оценка комиссии за одну сторону сделки (0.05%)
COOLDOWN_SEC = 45 * 60       # пауза по монете после закрытия сделки
MIN_HOLD_SEC = 120           # не считать позицию закрытой вне бота в первые 2 минуты
FAIL_ALERT_AFTER = 5         # сколько подряд сбоев по монете до уведомления
_alerts = {}


def clean(t):
    """Убирает символы, ломающие Markdown в Telegram."""
    return str(t).replace("_", " ").replace("*", "").replace("`", "'")[:200]


def alert(send_fn, key, text, every=1800):
    """Отправляет предупреждение, но не чаще чем раз в every секунд для одного key."""
    now = time.time()
    if now - _alerts.get(key, 0) >= every:
        _alerts[key] = now
        send_fn("⚠️ " + text)


def msk_now():
    return datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=3)


def sync_positions(state, coins, key, sec, mode, sl_pct):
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
            active[sym] = (side, float(i.get("avgPrice", 0) or 0))

        for sym in coins:
            pos = state['positions'][sym]
            if sym in active and not pos['in_position']:
                side, ep = active[sym]
                stop = ep * (1 - sl_pct) if side == "LONG" else ep * (1 + sl_pct)
                pos.update({'in_position': True, 'side': side, 'entry_price': ep,
                            'stop': stop, 'be': False, 'opened_ts': 0})
            elif sym in active and pos['in_position'] and pos['side'] != active[sym][0]:
                side, ep = active[sym]
                stop = ep * (1 - sl_pct) if side == "LONG" else ep * (1 + sl_pct)
                pos.update({'side': side, 'entry_price': ep, 'stop': stop, 'be': False})
            elif sym not in active and pos['in_position']:
                if time.time() - pos.get('opened_ts', 0) < MIN_HOLD_SEC:
                    continue
                lbl = coins[sym]['label']
                pos.update({'in_position': False, 'side': None, 'entry_price': 0.0, 'be': False,
                            'cooldown_until': time.time() + COOLDOWN_SEC})
                state.setdefault('pending_msgs', []).append(
                    f"ℹ️ Позиция {lbl} закрылась на бирже вне бота (вручную, стоп или ликвидация). "
                    f"В статистику бота эта сделка не попала, смотри историю BingX.")
    except Exception as e:
        print("Sync:", e)


def record_trade(state, lbl, pnl):
    state['trades_count'] += 1
    state['daily_trades'] += 1
    state['total_profit'] += pnl
    state['daily_profit'] += pnl
    state['coin_stats'][lbl] = state['coin_stats'].get(lbl, 0.0) + pnl
    if pnl > 0:
        state['wins'] += 1
    else:
        state['losses'] += 1


def run_engine(state, coins, key, sec, mode, unit, cfg, order_fn, send_fn, bal_fn, log_fn):
    sl, tp, be, min_atr = cfg['sl'], cfg['tp'], cfg['be'], cfg['atr']
    state.setdefault('pending_msgs', [])
    fails = {s: 0 for s in coins}

    sync_positions(state, coins, key, sec, mode, sl)

    start = msk_now()
    if start.hour == 21:
        # перезапуск в час отчёта: не отправлять отчёт повторно
        state['last_report_date'] = start.strftime("%Y-%m-%d")

    if state['chat_id']:
        opened = [coins[s]['label'] for s in coins if state['positions'][s]['in_position']]
        note = f"\nПодхвачены сделки: `{', '.join(opened)}`" if opened else ""
        trading = "включена" if state['is_running'] else "на паузе"
        send_fn(f"🧠 *Pro v2.3 ({mode}) запущен!*\nТорговля: {trading}{note}")
    log_fn(f"Pro v2.3 ({mode}) запущен.")

    def manage(sym, lbl, amt, pos, price):
        """Сопровождение открытой позиции. Работает всегда, даже на паузе."""
        side, ep = pos['side'], pos['entry_price']
        if ep <= 0:
            return
        if side == 'LONG':
            if not pos['be'] and (price - ep) / ep >= be:
                pos['stop'], pos['be'] = ep * 1.0015, True
                send_fn(f"🛡 *БЕЗУБЫТОК `{lbl}` (LONG)*: `${pos['stop']:,.2f}`")
            hit_tp = price >= ep * (1 + tp)
            hit_sl = price <= pos['stop']
            close_side = "SELL"
        else:
            if not pos['be'] and (ep - price) / ep >= be:
                pos['stop'], pos['be'] = ep * 0.9985, True
                send_fn(f"🛡 *БЕЗУБЫТОК `{lbl}` (SHORT)*: `${pos['stop']:,.2f}`")
            hit_tp = price <= ep * (1 - tp)
            hit_sl = price >= pos['stop']
            close_side = "BUY"

        if not (hit_tp or hit_sl):
            return

        r = order_fn(sym, close_side, side, amt)
        if r.get("code") == 0:
            gross = (price - ep) * amt if side == 'LONG' else (ep - price) * amt
            pnl = gross - (ep + price) * amt * FEE_RATE
            was_be = pos['be']
            pos.update({'in_position': False, 'side': None, 'entry_price': 0.0, 'be': False,
                        'cooldown_until': time.time() + COOLDOWN_SEC})
            record_trade(state, lbl, pnl)
            log_fn(f"CLOSE {side} {lbl}: {pnl:+.2f} {unit}")
            if hit_tp:
                title = "💰 *ТЕЙК*"
            elif was_be:
                title = "🛡 *БЕЗУБЫТОК-ВЫХОД*"
            else:
                title = "🛑 *СТОП*"
            send_fn(f"{title} {side} `{lbl}`: `{pnl:+.2f} {unit}` (с оценкой комиссии)")
        else:
            alert(send_fn, f"close_{sym}",
                  f"Не удалось закрыть {lbl} {side}: {clean(r.get('msg', r))}\n"
                  f"Позиция остаётся открытой, повтор через минуту. Проверь BingX!",
                  every=600)

    def try_enter(sym, lbl, amt, pos, price, rsi, atr, trend):
        """Поиск входа. Вызывается только если торговля включена."""
        if time.time() < pos.get('cooldown_until', 0):
            return
        if atr < min_atr:
            return
        if trend == "UP" and rsi <= 42.0:
            side, order_side = "LONG", "BUY"
        elif trend == "DOWN" and rsi >= 58.0:
            side, order_side = "SHORT", "SELL"
        else:
            return

        r = order_fn(sym, order_side, side, amt)
        if r.get("code") == 0:
            if side == "LONG":
                stop, take = price * (1 - sl), price * (1 + tp)
            else:
                stop, take = price * (1 + sl), price * (1 - tp)
            pos.update({'in_position': True, 'side': side, 'entry_price': price,
                        'stop': stop, 'be': False, 'opened_ts': time.time()})
            log_fn(f"{side} {lbl} по ${price:,.2f}")
            icon = "🟢" if side == "LONG" else "🔴"
            send_fn(f"{icon} *PRO-ВХОД {side} `{lbl}`*\n"
                    f"Вход: `${price:,.2f}` | RSI: `{rsi:.1f}`\n"
                    f"Тейк: `${take:,.2f}` | Стоп: `${stop:,.2f}`")
        else:
            alert(send_fn, f"open_{sym}",
                  f"Ордер на вход {lbl} {side} отклонён: {clean(r.get('msg', r))}")

    def process(sym, c):
        price, ema, rsi, atr, trend = calc_indicators(sym, mode=mode)
        pos = state['positions'][sym]
        pos['last_price'], pos['rsi'], pos['atr'] = price, round(rsi, 1), round(atr, 2)
        amt, lbl = c["amount"], c["label"]
        if pos['in_position']:
            manage(sym, lbl, amt, pos, price)
        elif state['is_running']:
            try_enter(sym, lbl, amt, pos, price, rsi, atr, trend)

    while True:
        try:
            now_msk = msk_now()
            today = now_msk.strftime("%Y-%m-%d")
            if now_msk.hour == 21 and state['last_report_date'] != today:
                state['last_report_date'] = today
                try:
                    bal = f"{bal_fn():,.2f} {unit}"
                except Exception:
                    bal = "н/д"
                send_fn(f"📅 *ОТЧЁТ ЗА ДЕНЬ (21:00 МСК)*\n"
                        f"• Сделок: `{state['daily_trades']}` | Итог: `{state['daily_profit']:+.2f} {unit}`\n"
                        f"• Баланс: `{bal}`")
                state['daily_trades'], state['daily_profit'] = 0, 0.0

            sync_positions(state, coins, key, sec, mode, sl)

            while state['pending_msgs']:
                send_fn(state['pending_msgs'].pop(0))

            for sym, c in coins.items():
                try:
                    process(sym, c)
                    fails[sym] = 0
                except Exception as e:
                    fails[sym] += 1
                    print(sym, e)
                    if fails[sym] >= FAIL_ALERT_AFTER:
                        alert(send_fn, f"fail_{sym}",
                              f"{c['label']}: {fails[sym]} сбоев подряд. Последняя ошибка: {clean(e)}")
        except Exception as e:
            print("Engine loop:", e)
            alert(send_fn, "loop", f"Ошибка в торговом цикле: {clean(e)}")
        time.sleep(60)
