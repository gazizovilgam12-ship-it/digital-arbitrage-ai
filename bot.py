def trading_loop():
    if state['is_running'] and state['chat_id']:
        notify("🧠 *Pro-алгоритм запущен!*\nСтратегия: `EMA-50 + RSI-14 (15m)`\nРежим: `LONG & SHORT` + `Безубыток`.")
        add_log("Pro-алгоритм (EMA-50 + RSI-14) активирован.")
    while True:
        if state['is_running']:
            for symbol, cfg in COINS.items():
                try:
                    price, ema, rsi, trend = get_indicators(symbol)
                    pos = state['positions'][symbol]
                    amt, lbl = cfg["amount"], cfg["label"]
                    if not pos['in_position']:
                        if trend == "UP" and rsi <= 42.0:
                            if trade_order(symbol, "BUY", "LONG", amt).get("code") == 0:
                                pos.update({'in_position': True, 'side': 'LONG', 'entry_price': price, 'stop_price': price * (1 - STOP_LOSS_PCT), 'breakeven': False})
                                add_log(f"LONG {lbl} по ${price:,.2f} (RSI {rsi:.1f})")
                                notify(f"🟢 *PRO-ВХОД LONG `{lbl}`*\nЦена: `${price:,.2f}` | RSI: `{rsi:.1f}`\nТейк: `${price*(1+TAKE_PROFIT_PCT):,.2f}` | Стоп: `${pos['stop_price']:,.2f}`")
                        elif trend == "DOWN" and rsi >= 58.0:
                            if trade_order(symbol, "SELL", "SHORT", amt).get("code") == 0:
                                pos.update({'in_position': True, 'side': 'SHORT', 'entry_price': price, 'stop_price': price * (1 + STOP_LOSS_PCT), 'breakeven': False})
                                add_log(f"SHORT {lbl} по ${price:,.2f} (RSI {rsi:.1f})")
                                notify(f"🔴 *PRO-ВХОД SHORT `{lbl}`*\nЦена: `${price:,.2f}` | RSI: `{rsi:.1f}`\nТейк: `${price*(1-TAKE_PROFIT_PCT):,.2f}` | Стоп: `${pos['stop_price']:,.2f}`")
                    else:
                        entry = pos['entry_price']
                        if pos['side'] == 'LONG':
                            if not pos['breakeven'] and (price - entry) / entry >= BREAKEVEN_TRIGGER:
                                pos['stop_price'], pos['breakeven'] = entry * 1.0015, True
                                add_log(f"Безубыток LONG {lbl} -> ${pos['stop_price']:,.2f}")
                                notify(f"🛡 *БЕЗУБЫТОК `{lbl}` (LONG)*: `${pos['stop_price']:,.2f}`")
                            if price >= entry * (1 + TAKE_PROFIT_PCT) or price <= pos['stop_price']:
                                if trade_order(symbol, "SELL", "LONG", amt).get("code") == 0:
                                    profit = (price - entry) * amt
                                    pos.update({'in_position': False, 'side': None, 'entry_price': 0.0, 'breakeven': False})
                                    state['trades_count'] += 1
                                    state['total_profit_vst'] += profit
                                    add_log(f"CLOSE LONG {lbl}: {profit:+.2f} VST")
                                    notify(f"{'💰 *ТЕЙК*' if profit > 0 else '🛑 *СТОП*'} LONG `{lbl}`: `{profit:+.2f} VST`")
                        elif pos['side'] == 'SHORT':
                            if not pos['breakeven'] and (entry - price) / entry >= BREAKEVEN_TRIGGER:
                                pos['stop_price'], pos['breakeven'] = entry * 0.9985, True
                                add_log(f"Безубыток SHORT {lbl} -> ${pos['stop_price']:,.2f}")
                                notify(f"🛡 *БЕЗУБЫТОК `{lbl}` (SHORT)*: `${pos['stop_price']:,.2f}`")
                            if price <= entry * (1 - TAKE_PROFIT_PCT) or price >= pos['stop_price']:
                                if trade_order(symbol, "BUY", "SHORT", amt).get("code") == 0:
                                    profit = (entry - price) * amt
                                    pos.update({'in_position': False, 'side': None, 'entry_price': 0.0, 'breakeven': False})
                                    state['trades_count'] += 1
                                    state['total_profit_vst'] += profit
                                    add_log(f"CLOSE SHORT {lbl}: {profit:+.2f} VST")
                                    notify(f"{'💰 *ТЕЙК*' if profit > 0 else '🛑 *СТОП*'} SHORT `{lbl}`: `{profit:+.2f} VST`")
                except Exception as e:
                    print(symbol, e)
        time.sleep(60)

def main_keyboard():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("▶️ Старт торговли", "⏸ Стоп торговли")
    kb.row("💼 Баланс и позиции", "🧠 Теханализ (EMA + RSI)")
    return kb

@bot.message_handler(commands=['start'])
def handle_start(m):
    state['chat_id'] = m.chat.id
    bot.send_message(m.chat.id, "🧠 *Digital Arbitrage AI — Pro Terminal*\nИндикаторы: `EMA-50 + RSI-14 (15m)`\nРежим: `LONG & SHORT` + `Безубыток`", parse_mode='Markdown', reply_markup=main_keyboard())

@bot.message_handler(func=lambda m: m.text == "▶️ Старт торговли")
def handle_run(m):
    state['chat_id'] = m.chat.id
    state['is_running'] = True
    bot.send_message(m.chat.id, "✅ *Pro-торговля ЗАПУЩЕНА!*", parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "⏸ Стоп торговли")
def handle_stop(m):
    state['is_running'] = False
    bot.send_message(m.chat.id, "⏸ *Торговля ОСТАНОВЛЕНА.*", parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "💼 Баланс и позиции")
def handle_balance(m):
    state['chat_id'] = m.chat.id
    try: bal = f"{get_vst_balance():,.2f}"
    except Exception as e: bal = f"Ошибка ({e})"
    st = "🟢 Работает" if state['is_running'] else "🔴 На паузе"
    lines = [f"• {c['label']}: *{state['positions'][s]['side']}* по `${state['positions'][s]['entry_price']:,.2f}`" if state['positions'][s]['in_position'] else f"• {c['label']}: ⚪ Ждёт сигнал (RSI `{state['positions'][s]['rsi']}`)" for s, c in COINS.items()]
    bot.send_message(m.chat.id, f"💼 *Демо-счет BingX:*\n• Баланс: `{bal}` VST | {st}\n• Сделок: `{state['trades_count']}` | Прибыль: `{state['total_profit_vst']:+.2f} VST`\n\n" + "\n".join(lines), parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "🧠 Теханализ (EMA + RSI)")
def handle_ta(m):
    lines = []
    for s, c in COINS.items():
        try:
            price, ema, rsi, trend = get_indicators(s)
            arrow = "↗️ Рост (ищем LONG)" if trend == "UP" else "↘️ Падение (ищем SHORT)"
            lines.append(f"*{c['label']}* (`${price:,.2f}`)\n  EMA-50: `${ema:,.2f}` | RSI: `{rsi:.1f}`\n  Тренд: {arrow}")
        except Exception as e:
            lines.append(f"*{c['label']}*: ошибка ({e})")
    bot.send_message(m.chat.id, "🧠 *Теханализ 15m свечей:*\n\n" + "\n\n".join(lines), parse_mode='Markdown')

@app.route('/')
def index(): return "Digital Arbitrage AI Pro Bot is running 24/7!"

@app.route('/api/stats')
def api_stats():
    try: bal = get_vst_balance()
    except Exception: bal = None
    r = jsonify({"is_running": state['is_running'], "balance_vst": bal, "trades_count": state['trades_count'], "total_profit_vst": round(state['total_profit_vst'], 2), "positions": state['positions'], "logs": state['recent_logs']})
    r.headers.add("Access-Control-Allow-Origin", "*")
    return r

if __name__ == '__main__':
    threading.Thread(target=lambda: app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 10000))), daemon=True).start()
    threading.Thread(target=trading_loop, daemon=True).start()
    bot.infinity_polling(skip_pending=True)
