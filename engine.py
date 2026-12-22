import time
import datetime
import threading
from strategy import (bingx_req, calc_indicators, place_conditional, cancel_order,
                      get_open_orders, get_order_id, round_price)

FEE_RATE = 0.0005            # оценка комиссии за одну сторону сделки (0.05%)
COOLDOWN_SEC = 45 * 60       # пауза по монете после закрытия сделки
MIN_HOLD_SEC = 120           # не считать позицию закрытой вне бота в первые 2 минуты
FAIL_ALERT_AFTER = 5         # сколько подряд сбоев по монете до уведомления
PROT_FAIL_CLOSE = 3          # сколько циклов подряд без стопа на бирже до экстренного закрытия
BACKUP_MARGIN = 0.001        # программный стоп/тейк срабатывает на 0.1% позже биржевого
PRICE_TOL = 0.0005           # допуск при сравнении цены ордера на бирже (0.05%)
COND_TYPES = ("STOP_MARKET", "TAKE_PROFIT_MARKET")
_alerts = {}
_sync_lock = threading.Lock()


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


def _ps(o):
    return str(o.get('positionSide', '')).upper()


def _fnum(x):
    try:
        return float(x)
    except Exception:
        return 0.0


def _same(a, b):
    return b > 0 and abs(a - b) / b < PRICE_TOL


def _tp_price(pos, tp_pct):
    ep = pos['entry_price']
    return ep * (1 + tp_pct) if pos['side'] == "LONG" else ep * (1 - tp_pct)


def cleanup_orders(key, sec, mode, sym, side):
    """Отменяет условные ордера (стоп/тейк) по монете и стороне.
    Возвращает True, если всё отменено или отменять нечего."""
    orders, r = get_open_orders(key, sec, sym, mode)
    if r.get("code") != 0:
        return False
    ok = True
    for o in orders:
        if o.get('type') in COND_TYPES and _ps(o) == side:
            rc = cancel_order(key, sec, sym, o.get('orderId'), mode)
            if rc.get("code") != 0:
                ok = False
    return ok


def classify_exit(key, sec, mode, sym, pos, tp_pct):
    """Пытается понять, что закрыло позицию на бирже: стоп или тейк.
    Возвращает ("sl"|"tp"|None, цена выхода)."""
    side, ep = pos['side'], pos['entry_price']
    tp_price = _tp_price(pos, tp_pct)
    if pos.get('sl_id') and pos.get('tp_id'):
        orders, r = get_open_orders(key, sec, sym, mode)
        if r.get("code") == 0:
            mine = [o for o in orders if _ps(o) == side]
            has_sl = any(o.get('type') == "STOP_MARKET" for o in mine)
            has_tp = any(o.get('type') == "TAKE_PROFIT_MARKET" for o in mine)
            if has_tp and not has_sl:
                return "sl", pos['stop']
            if has_sl and not has_tp:
                return "tp", tp_price
    lp = pos.get('last_price', 0.0) or 0.0
    if lp > 0 and ep > 0:
        if side == "LONG":
            if lp >= tp_price * 0.998:
                return "tp", tp_price
            if lp <= pos['stop'] * 1.002:
                return "sl", pos['stop']
        else:
            if lp <= tp_price * 1.002:
                return "tp", tp_price
            if lp >= pos['stop'] * 0.998:
                return "sl", pos['stop']
    return None, 0.0


def sync_positions(state, coins, key, sec, mode, sl_pct):
    with _sync_lock:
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
                                'stop': stop, 'be': False, 'opened_ts': 0,
                                'sl_id': None, 'tp_id': None, 'adopted': False,
                                'prot_fail': 0, 'need_cleanup': None})
                elif sym in active and pos['in_position'] and pos['side'] != active[sym][0]:
                    side, ep = active[sym]
                    stop = ep * (1 - sl_pct) if side == "LONG" else ep * (1 + sl_pct)
                    pos.update({'side': side, 'entry_price': ep, 'stop': stop, 'be': False,
                                'sl_id': None, 'tp_id': None, 'adopted': False, 'prot_fail': 0})
                elif sym not in active and pos['in_position']:
                    if time.time() - pos.get('opened_ts', 0) < MIN_HOLD_SEC:
                        continue
                    lbl = coins[sym]['label']
                    amt = coins[sym]['amount']
                    old_side, ep = pos['side'], pos['entry_price']
                    was_be = pos['be']
                    kind, exit_price = classify_exit(key, sec, mode, sym, pos,
                                                     state.get('tp_pct', 0.016))
                    pos.update({'in_position': False, 'side': None, 'entry_price': 0.0, 'be': False,
                                'cooldown_until': time.time() + COOLDOWN_SEC,
                                'sl_id': None, 'tp_id': None, 'need_cleanup': old_side})
                    if kind and ep > 0:
                        gross = (exit_price - ep) * amt if old_side == "LONG" else (ep - exit_price) * amt
                        pnl = gross - (ep + exit_price) * amt * FEE_RATE
                        record_trade(state, lbl, pnl)
                        if kind == "tp":
                            title = "💰 *ТЕЙК на бирже*"
                        elif was_be:
                            title = "🛡 *БЕЗУБЫТОК-ВЫХОД на бирже*"
                        else:
                            title = "🛑 *СТОП на бирже*"
                        state.setdefault('pending_msgs', []).append(
                            f"{title} {old_side} `{lbl}`: `{pnl:+.2f} {state.get('unit', '')}` "
                            f"(оценка по цене стопа/тейка, точные цифры смотри в истории BingX)")
                    else:
                        state.setdefault('pending_msgs', []).append(
                            f"ℹ️ Позиция {lbl} закрылась на бирже вне бота (вручную или ликвидация). "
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
    state['tp_pct'] = tp
    state['unit'] = unit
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

    # ---------- защита на бирже ----------

    def reconcile(sym, lbl, amt, pos):
        """Сверяет стоп/тейк на бирже с тем, что должно быть, и исправляет.
        Возвращает (статус, заметки, предупреждения).
        статус: ok (стоп на бирже есть), fail (стопа нет и поставить не удалось),
        unknown (не удалось прочитать ордера)."""
        side = pos['side']
        orders, r = get_open_orders(key, sec, sym, mode)
        if r.get("code") != 0:
            return "unknown", [], []
        mine = [o for o in orders if _ps(o) == side]
        sls = [o for o in mine if o.get('type') == "STOP_MARKET"]
        tps = [o for o in mine if o.get('type') == "TAKE_PROFIT_MARKET"]
        notes, warns = [], []
        ep = pos['entry_price']

        # Подхваченная после рестарта позиция: берём стоп с биржи, если он есть
        if not pos.get('adopted', True):
            pos['adopted'] = True
            cands = [_fnum(o.get('stopPrice')) for o in sls]
            cands = [x for x in cands if x > 0]
            if side == "LONG":
                valid = [x for x in cands if ep * (1 - sl * 1.5) <= x <= ep * 1.003]
                if valid:
                    pos['stop'] = max(valid)
                    pos['be'] = pos['stop'] >= ep
            else:
                valid = [x for x in cands if ep * 0.997 <= x <= ep * (1 + sl * 1.5)]
                if valid:
                    pos['stop'] = min(valid)
                    pos['be'] = pos['stop'] <= ep

        # --- стоп-лосс ---
        want_sl = pos['stop']
        keep = None
        for o in sls:
            if _same(_fnum(o.get('stopPrice')), want_sl):
                keep = o
                break
        new_sl = None
        placed_ok = keep is not None
        if keep is None:
            rs = place_conditional(key, sec, sym, side, amt, "STOP_MARKET", want_sl, mode)
            if rs.get("code") == 0:
                placed_ok = True
                new_sl = get_order_id(rs) or "placed"
                notes.append(f"стоп {round_price(want_sl):,}")
            else:
                warns.append(f"стоп не поставлен: {clean(rs.get('msg', rs))}")
        if placed_ok:
            for o in sls:
                if o is not keep:
                    cancel_order(key, sec, sym, o.get('orderId'), mode)
        sl_ok = placed_ok or bool(sls)
        if keep is not None:
            pos['sl_id'] = str(keep.get('orderId'))
        elif new_sl:
            pos['sl_id'] = new_sl
        elif sls:
            pos['sl_id'] = str(sls[0].get('orderId'))
        else:
            pos['sl_id'] = None

        # --- тейк-профит ---
        want_tp = _tp_price(pos, tp)
        keep_tp = None
        for o in tps:
            if _same(_fnum(o.get('stopPrice')), want_tp):
                keep_tp = o
                break
        new_tp = None
        tp_placed = keep_tp is not None
        if keep_tp is None:
            rt = place_conditional(key, sec, sym, side, amt, "TAKE_PROFIT_MARKET", want_tp, mode)
            if rt.get("code") == 0:
                tp_placed = True
                new_tp = get_order_id(rt) or "placed"
                notes.append(f"тейк {round_price(want_tp):,}")
            else:
                warns.append(f"тейк не поставлен: {clean(rt.get('msg', rt))}")
        if tp_placed:
            for o in tps:
                if o is not keep_tp:
                    cancel_order(key, sec, sym, o.get('orderId'), mode)
        if keep_tp is not None:
            pos['tp_id'] = str(keep_tp.get('orderId'))
        elif new_tp:
            pos['tp_id'] = new_tp
        elif tps:
            pos['tp_id'] = str(tps[0].get('orderId'))
        else:
            pos['tp_id'] = None

        return ("ok" if sl_ok else "fail"), notes, warns

    def protect(sym, lbl, amt, pos):
        status, notes, warns = reconcile(sym, lbl, amt, pos)
        if status == "unknown":
            return status
        if notes:
            send_fn(f"🛡 *Биржа `{lbl}` {pos['side']}:* " + ", ".join(notes))
        if warns:
            alert(send_fn, f"prot_warn_{sym}", f"{lbl}: " + "; ".join(warns), every=900)
        if status == "ok":
            pos['prot_fail'] = 0
        else:
            pos['prot_fail'] = pos.get('prot_fail', 0) + 1
        return status

    def do_close(sym, lbl, amt, pos, price, reason):
        """Закрывает позицию рыночным ордером, считает статистику, чистит ордера на бирже."""
        side, ep = pos['side'], pos['entry_price']
        close_side = "SELL" if side == "LONG" else "BUY"
        r = order_fn(sym, close_side, side, amt)
        if r.get("code") != 0:
            alert(send_fn, f"close_{sym}",
                  f"Не удалось закрыть {lbl} {side}: {clean(r.get('msg', r))}\n"
                  f"Позиция остаётся открытой, повтор через минуту. Проверь BingX!",
                  every=600)
            return False
        gross = (price - ep) * amt if side == 'LONG' else (ep - price) * amt
        pnl = gross - (ep + price) * amt * FEE_RATE
        was_be = pos['be']
        pos.update({'in_position': False, 'side': None, 'entry_price': 0.0, 'be': False,
                    'cooldown_until': time.time() + COOLDOWN_SEC,
                    'sl_id': None, 'tp_id': None})
        record_trade(state, lbl, pnl)
        log_fn(f"CLOSE {side} {lbl}: {pnl:+.2f} {unit}")
        if reason == "tp":
            title = "💰 *ТЕЙК*"
        elif reason == "prot":
            title = "🚨 *ЭКСТРЕННОЕ ЗАКРЫТИЕ (стоп на бирже не встал)*"
        elif was_be:
            title = "🛡 *БЕЗУБЫТОК-ВЫХОД*"
        else:
            title = "🛑 *СТОП*"
        send_fn(f"{title} {side} `{lbl}`: `{pnl:+.2f} {unit}` (с оценкой комиссии)")
        try:
            ok = cleanup_orders(key, sec, mode, sym, side)
        except Exception:
            ok = False
        pos['need_cleanup'] = None if ok else side
        return True

    # ---------- сопровождение и вход ----------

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
