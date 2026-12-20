import time, datetime
from strategy import bingx_req, calc_indicators

def sync_positions(state, coins, key, sec, mode, sl_pct):
    try:
        d = bingx_req(key, sec, "GET", "/openApi/swap/v2/user/positions", signed=True, mode=mode)
        if d.get("code") == 0:
            active = {i.get("symbol"): ("LONG" if float(i.get("positionAmt", 0)) > 0 else "SHORT", float(i.get("avgPrice", 0))) for i in d.get("data", []) if i.get("symbol") in coins and abs(float(i.get("positionAmt", 0))) > 0}
            for sym in coins:
                pos = state['positions'][sym]
                if sym in active and not pos['in_position']:
                    side, ep = active[sym]
                    pos.update({'in_position': True, 'side': side, 'entry_price': ep, 'stop': ep * (1 - sl_pct if side == "LONG" else 1 + sl_pct), 'be': False})
                elif sym not in active and pos['in_position']:
                    pos.update({'in_position': False, 'side': None, 'entry_price': 0.0, 'be': False})
    except Exception as e:
        print("Sync:", e)

def record_trade(state, lbl, pnl):
    state['trades_count'] += 1
    state['daily_trades'] += 1
    state['total_profit'] += pnl
    state['daily_profit'] += pnl
    state['coin_stats'][lbl] = state['coin_stats'].get(lbl, 0.0) + pnl
    if pnl > 0: state['wins'] += 1
    else: state['losses'] += 1

def run_engine(state, coins, key, sec, mode, unit, cfg, order_fn, send_fn, bal_fn, log_fn):
    sl, tp, be, min_atr = cfg['sl'], cfg['tp'], cfg['be'], cfg['atr']
    sync_positions(state, coins, key, sec, mode, sl)
    if state['is_running'] and state['chat_id']:
        opened = [coins[s]['label'] for s in coins if state['positions'][s]['in_position']]
        note = f"\nПодхвачены сделки: `{', '.join(opened)}`" if opened else ""
        send_fn(f"🧠 *Pro v2.2 ({mode}) запущен!*{note}")
        log_fn(f"Pro v2.2 ({mode}) запущен.")
    while True:
        now_msk = datetime.datetime.utcnow() + datetime.timedelta(hours=3)
        today = now_msk.strftime("%Y-%m-%d")
        if now_msk.hour == 21 and state['last_report_date'] != today:
            state['last_report_date'] = today
            try: bal = f"{bal_fn():,.2f} {unit}"
            except Exception: bal = "н/д"
            send_fn(f"📅 *ОТЧЁТ ЗА ДЕНЬ (21:00 МСК)*\n• Сделок: `{state['daily_trades']}` | Итог: `{state['daily_profit']:+.2f} {unit}`\n• Баланс: `{bal}`")
            state['daily_trades'], state['daily_profit'] = 0, 0.0
        if state['is_running']:
            sync_positions(state, coins, key, sec, mode, sl)
            for sym, c in coins.items():
                try:
                    price, ema, rsi, atr, trend = calc_indicators(sym, mode=mode)
                    pos = state['positions'][sym]
                    pos['last_price'], pos['rsi'], pos['atr'] = price, round(rsi, 1), round(atr, 2)
                    amt, lbl = c["amount"], c["label"]
                    if not pos['in_position']:
                        if atr < min_atr: continue
                        if trend == "UP" and rsi <= 42.0 and order_fn(sym, "BUY", "LONG", amt).get("code") == 0:
                            pos.update({'in_position': True, 'side': 'LONG', 'entry_price': price, 'stop': price * (1 - sl), 'be': False})
                            log_fn(f"LONG {lbl} по ${price:,.2f}")
                            send_fn(f"🟢 *PRO-ВХОД LONG `{lbl}`*\nВход: `${price:,.2f}` | RSI: `{rsi:.1f}`\nТейк: `${price*(1+tp):,.2f}` | Стоп: `${pos['stop']:,.2f}`")
                        elif trend == "DOWN" and rsi >= 58.0 and order_fn(sym, "SELL", "SHORT", amt).get("code") == 0:
                            pos.update({'in_position': True, 'side': 'SHORT', 'entry_price': price, 'stop': price * (1 + sl), 'be': False})
                            log_fn(f"SHORT {lbl} по ${price:,.2f}")
                            send_fn(f"🔴 *PRO-ВХОД SHORT `{lbl}`*\nВход: `${price:,.2f}` | RSI: `{rsi:.1f}`\nТейк: `${price*(1-tp):,.2f}` | Стоп: `${pos['stop']:,.2f}`")
                    else:
                        ep = pos['entry_price']
                        if pos['side'] == 'LONG':
                            if not pos['be'] and (price - ep) / ep >= be:
                                pos['stop'], pos['be'] = ep * 1.0015, True
                                send_fn(f"🛡 *БЕЗУБЫТОК `{lbl}` (LONG)*: `${pos['stop']:,.2f}`")
                            if (price >= ep * (1 + tp) or price <= pos['stop']) and order_fn(sym, "SELL", "LONG", amt).get("code") == 0:
                                pnl = (price - ep) * amt
                                pos.update({'in_position': False, 'side': None, 'entry_price': 0.0, 'be': False})
                                record_trade(state, lbl, pnl)
                                log_fn(f"CLOSE LONG {lbl}: {pnl:+.2f} {unit}")
                                send_fn(f"{'💰 *ТЕЙК*' if pnl > 0 else '🛑 *СТОП*'} LONG `{lbl}`: `{pnl:+.2f} {unit}`")
                        elif pos['side'] == 'SHORT':
                            if not pos['be'] and (ep - price) / ep >= be:
                                pos['stop'], pos['be'] = ep * 0.9985, True
                                send_fn(f"🛡 *БЕЗУБЫТОК `{lbl}` (SHORT)*: `${pos['stop']:,.2f}`")
                            if (price <= ep * (1 - tp) or price >= pos['stop']) and order_fn(sym, "BUY", "SHORT", amt).get("code") == 0:
                                pnl = (ep - price) * amt
                                pos.update({'in_position': False, 'side': None, 'entry_price': 0.0, 'be': False})
                                record_trade(state, lbl, pnl)
                                log_fn(f"CLOSE SHORT {lbl}: {pnl:+.2f} {unit}")
                                send_fn(f"{'💰 *ТЕЙК*' if pnl > 0 else '🛑 *СТОП*'} SHORT `{lbl}`: `{pnl:+.2f} {unit}`")
                except Exception as e:
                    print(sym, e)
        time.sleep(60)
