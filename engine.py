import time
from strategy import calc_indicators
from protect import sync_protection, cancel_all_cond
from positions import (clean, alert, msk_now, calc_pnl, levels, record_trade,
                       sync_positions, exchange_pnl, FEE_RATE, COOLDOWN_SEC)
from risk import check_entry
from sizing import calc_qty

FAIL_ALERT_AFTER = 5      # сбоев подряд по монете до уведомления
PROT_FAIL_CLOSE = 3       # циклов без защиты на бирже до аварийного закрытия
BACKUP_MARGIN = 0.001     # запасной стоп в боте срабатывает на 0.1% позже биржевого


def run_engine(state, coins, key, sec, mode, unit, cfg, order_fn, send_fn, bal_fn, log_fn):
    sl, tp, be, min_atr = cfg['sl'], cfg['tp'], cfg['be'], cfg['atr']
    state['tp_pct'], state['unit'] = tp, unit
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
        send_fn(f"🧠 *Pro v2.3 ({mode}) запущен!*\nТорговля: {trading}\n"
                f"Стоп и тейк на бирже: включены{note}")
    log_fn(f"Pro v2.3 ({mode}) запущен.")

    def take_of(pos):
        return pos.get('take') or levels(pos['side'], pos['entry_price'], sl, tp)[1]

    def protect(sym, lbl, amt, pos):
        """Ставит или поправляет стоп и тейк на бирже. True, False или None (биржа молчит)."""
        r = sync_protection(key, sec, mode, sym, pos['side'], amt, pos['stop'], take_of(pos))
        if r['placed']:
            send_fn(f"🛡 Биржа {lbl} {pos['side']}: " + ", ".join(r['placed']))
        for w in r['warn']:
            alert(send_fn, f"prot_{sym}", f"{lbl}: {clean(w)}", every=600)
        if r['ok'] is True:
            pos['prot'], pos['prot_fail'] = True, 0
        elif r['ok'] is False:
            pos['prot'] = False
            pos['prot_fail'] = pos.get('prot_fail', 0) + 1
        return r['ok']

    def do_close(sym, lbl, amt, pos, price, reason):
        side, ep = pos['side'], pos['entry_price']
        close_side = "SELL" if side == "LONG" else "BUY"
        r = order_fn(sym, close_side, side, amt)
        if r.get("code") != 0:
            alert(send_fn, f"close_{sym}",
                  f"Не удалось закрыть {lbl} {side}: {clean(r.get('msg', r))}\n"
                  f"Позиция остаётся открытой, повтор через минуту. Проверь BingX!",
                  every=600)
            return False
        guess = calc_pnl(side, ep, price, amt)
        was_be = pos['be']
        opened_ts = pos.get('opened_ts', 0)
        pos.update({'in_position': False, 'side': None, 'entry_price': 0.0, 'be': False,
                    'prot': False, 'prot_fail': 0, 'amt': 0.0,
                    'cooldown_until': time.time() + COOLDOWN_SEC})
        pos['need_cleanup'] = cancel_all_cond(key, sec, mode, sym) is None
        real = exchange_pnl(key, sec, mode, sym, opened_ts)
        pnl = guess if real is None else real
        kind = "tp" if reason == "tp" else ("be" if was_be else "sl")
        record_trade(state, lbl, pnl, kind)
        log_fn(f"CLOSE {side} {lbl}: {pnl:+.2f} {unit}")
        if reason == "tp":
            title = "💰 *ТЕЙК*"
        elif reason == "prot":
            title = "🚨 *ЗАКРЫТО: НЕ УДАЛОСЬ ПОСТАВИТЬ СТОП НА БИРЖЕ*"
        elif was_be:
            title = "🛡 *БЕЗУБЫТОК-ВЫХОД*"
        else:
            title = "🛑 *СТОП*"
        if real is not None:
            src = f"по данным BingX; оценка была {guess:+.2f}"
        else:
            src = "с оценкой комиссии"
        send_fn(f"{title} {side} `{lbl}`: `{pnl:+.2f} {unit}` ({src})")
        return True

    def manage(sym, lbl, amt, pos, price):
        """Сопровождение открытой позиции. Работает всегда, даже на паузе."""
        side, ep = pos['side'], pos['entry_price']
        if ep <= 0:
            return
        if side == 'LONG':
            if not pos['be'] and (price - ep) / ep >= be:
                pos['stop'], pos['be'] = ep * 1.0015, True
                send_fn(f"🛡 *БЕЗУБЫТОК `{lbl}` (LONG)*: `${pos['stop']:,.2f}`")
        else:
            if not pos['be'] and (ep - price) / ep >= be:
                pos['stop'], pos['be'] = ep * 0.9985, True
                send_fn(f"🛡 *БЕЗУБЫТОК `{lbl}` (SHORT)*: `${pos['stop']:,.2f}`")
        m = BACKUP_MARGIN if pos.get('prot') else 0.0
        take = take_of(pos)
        if side == 'LONG':
            hit_tp = price >= take * (1 + m)
            hit_sl = price <= pos['stop'] * (1 - m)
        else:
            hit_tp = price <= take * (1 - m)
            hit_sl = price >= pos['stop'] * (1 + m)
        if hit_tp or hit_sl:
            do_close(sym, lbl, amt, pos, price, "tp" if hit_tp else "sl")

    def risk_ok(lbl):
        """Проверка лимитов риска перед новым входом.
        Возвращает эквити, если входить можно, иначе None."""
        try:
            equity = bal_fn()
        except Exception as e:
            print("risk bal:", e)
            equity = None
        ok, why = check_entry(state, equity)
        if not ok:
            alert(send_fn, "risk_block", f"Вход {lbl} пропущен: {clean(why)}", every=1800)
            return None
        return equity

    def try_enter(sym, lbl, fallback, pos, price, rsi, atr, trend):
        """Поиск входа. Вызывается только если торговля включена.
        fallback: старый фиксированный объём, если данных биржи нет."""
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

        equity = risk_ok(lbl)
        if not equity:
            return

        qty, why = calc_qty(sym, equity, price, sl, fallback, mode)
        if qty <= 0:
            alert(send_fn, f"qty_{sym}", f"Вход {lbl} пропущен: {clean(why)}")
            return

        r = order_fn(sym, order_side, side, qty)
        if r.get("code") != 0:
            alert(send_fn, f"open_{sym}",
                  f"Ордер на вход {lbl} {side} (объём {qty}) отклонён: "
                  f"{clean(r.get('msg', r))}")
            return
        stop, take = levels(side, price, sl, tp)
        pos.update({'in_position': True, 'side': side, 'entry_price': price,
                    'stop': stop, 'take': take, 'be': False,
                    'opened_ts': time.time(), 'prot': False, 'prot_fail': 0,
                    'amt': qty})
        log_fn(f"{side} {lbl} по ${price:,.2f}, объём {qty}")
        icon = "🟢" if side == "LONG" else "🔴"
        send_fn(f"{icon} *PRO-ВХОД {side} `{lbl}`*\n"
                f"Вход: `${price:,.2f}` | RSI: `{rsi:.1f}`\n"
                f"Тейк: `${take:,.2f}` | Стоп: `${stop:,.2f}`\n"
                f"Объём: `{qty}` (~{qty * price:,.0f} {unit}, {why})")
        time.sleep(1.5)
        for _ in range(2):
            if protect(sym, lbl, qty, pos) is True:
                break
            time.sleep(1)
        pos['prot_fail'] = 0

    def process(sym, c):
        price, ema, rsi, atr, trend = calc_indicators(sym, mode=mode)
        pos = state['positions'][sym]
        pos['last_price'], pos['rsi'], pos['atr'] = price, round(rsi, 1), round(atr, 2)
        lbl = c["label"]
        if pos['in_position']:
            amt = pos.get('amt') or c["amount"]
            manage(sym, lbl, amt, pos, price)
            if pos['in_position']:
                protect(sym, lbl, amt, pos)
                if pos.get('prot_fail', 0) >= PROT_FAIL_CLOSE:
                    do_close(sym, lbl, amt, pos, price, "prot")
        else:
            if pos.get('need_cleanup'):
                if cancel_all_cond(key, sec, mode, sym) is not None:
                    pos['need_cleanup'] = False
            if state['is_running'] and not pos.get('need_cleanup'):
                try_enter(sym, lbl, c["amount"], pos, price, rsi, atr, trend)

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


# END engine.py
