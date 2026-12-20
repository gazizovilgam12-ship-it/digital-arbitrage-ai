import os, time, threading, telebot
from telebot import types
from flask import Flask, jsonify
from strategy import bingx_req, calc_ema_rsi

BOT_TOKEN = os.environ.get("BOT_TOKEN")
KEY = (os.environ.get("BINGX_API_KEY") or "").strip()
SEC = (os.environ.get("BINGX_SECRET_KEY") or "").strip()
ADMIN = (os.environ.get("ADMIN_CHAT_ID") or "").strip()

bot = telebot.TeleBot(BOT_TOKEN)
app = Flask(__name__)

COINS = {
    "BTC-USDT": {"amount": 0.002, "label": "BTC"},
    "ETH-USDT": {"amount": 0.05,  "label": "ETH"},
    "SOL-USDT": {"amount": 1.0,   "label": "SOL"},
}

SL_PCT = 0.008
TP_PCT = 0.016
BE_PCT = 0.007

state = {
    'chat_id': int(ADMIN) if ADMIN.isdigit() else None,
    'is_running': True if ADMIN.isdigit() else False,
    'trades_count': 0,
    'total_profit_vst': 0.0,
    'recent_logs': [],
    'positions': {s: {'in_position': False, 'side': None, 'entry_price': 0.0, 'stop': 0.0, 'be': False, 'last_price': 0.0, 'rsi': 50.0} for s in COINS}
}

def log(msg):
    state['recent_logs'].insert(0, f"[{time.strftime('%H:%M:%S')}] {msg}")
    state['recent_logs'] = state['recent_logs'][:20]

def get_bal():
    d = bingx_req(KEY, SEC, "GET", "/openApi/swap/v2/user/balance", signed=True)
    if d.get("code") == 0:
        b = d.get("data", {})
        if isinstance(b, dict) and "balance" in b:
            return float(b['balance'].get('availableMargin', 0))
        if isinstance(b, list) and b:
            return float(b[0].get('availableMargin', 0))
    raise Exception(d.get("msg", str(d)))

def order(symbol, side, direction, qty):
    p = {"symbol": symbol, "side": side, "positionSide": direction, "type": "MARKET", "quantity": qty}
    r = bingx_req(KEY, SEC, "POST", "/openApi/swap/v2/trade/order", p, signed=True)
    if r.get("code") == 109400:
        p["positionSide"] = "BOTH"
        r = bingx_req(KEY, SEC, "POST", "/openApi/swap/v2/trade/order", p, signed=True)
    return r

def send(txt):
    if state['chat_id']:
        try:
            bot.send_message(state['chat_id'], txt, parse_mode='Markdown')
        except Exception as e:
            print(e)

def loop():
    if state['is_running'] and state['chat_id']:
        send("🧠 *Pro-алгоритм запущен!*\nИндикаторы: `EMA-50 + RSI-14 (15m)`\nРежим: `LONG & SHORT` + `Безубыток`.")
        log("Pro-алгоритм активирован.")
    while True:
        if state['is_running']:
            for sym, cfg in COINS.items():
                try:
                    price, ema, rsi, trend = calc_ema_rsi(sym)
                    pos = state['positions'][sym]
                    pos['last_price'], pos['rsi'] = price, round(rsi, 1)
                    amt, lbl = cfg["amount"], cfg["label"]

                    if not pos['in_position']:
                        if trend == "UP" and rsi <= 42.0:
                            if order(sym, "BUY", "LONG", amt).get("code") == 0:
                                pos.update({'in_position': True, 'side': 'LONG', 'entry_price': price, 'stop': price * (1 - SL_PCT), 'be': False})
                                log(f"LONG {lbl} по ${price:,.2f} (RSI {rsi:.1f})")
                                send(f"🟢 *PRO-ВХОД LONG `{lbl}`*\nВход: `${price:,.2f}` | RSI: `{rsi:.1f}`\nТейк: `${price*(1+TP_PCT):,.2f}` | Стоп: `${pos['stop']:,.2f}`")
                        elif trend == "DOWN" and rsi >= 58.0:
                            if order(sym, "SELL", "SHORT", amt).get("code") == 0:
                                pos.update({'in_position': True, 'side': 'SHORT', 'entry_price': price, 'stop': price * (1 + SL_PCT), 'be': False})
                                log(f"SHORT {lbl} по ${price:,.2f} (RSI {rsi:.1f})")
                                send(f"🔴 *PRO-ВХОД SHORT `{lbl}`*\nВход: `${price:,.2f}` | RSI: `{rsi:.1f}`\nТейк: `${price*(1-TP_PCT):,.2f}` | Стоп: `${pos['stop']:,.2f}`")
                    else:
                        ep = pos['entry_price']
                        if pos['side'] == 'LONG':
                            if not pos['be'] and (price - ep) / ep >= BE_PCT:
                                pos['stop'], pos['be'] = ep * 1.0015, True
                                log(f"Безубыток LONG {lbl}")
                                send(f"🛡 *БЕЗУБЫТОК `{lbl}` (LONG)*: `${pos['stop']:,.2f}`")
                            if price >= ep * (1 + TP_PCT) or price <= pos['stop']:
                                if order(sym, "SELL", "LONG", amt).get("code") == 0:
                                    pnl = (price - ep) * amt
                                    pos.update({'in_position': False, 'side': None, 'entry_price': 0.0, 'be': False})
                                    state['trades_count'] += 1
                                    state['total_profit_vst'] += pnl
                                    log(f"CLOSE LONG {lbl}: {pnl:+.2f} VST")
                                    send(f"{'💰 *ТЕЙК*' if pnl > 0 else '🛑 *СТОП*'} LONG `{lbl}`: `{pnl:+.2f} VST`")
                        elif pos['side'] == 'SHORT':
                            if not pos['be'] and (ep - price) / ep >= BE_PCT:
                                pos['stop'], pos['be'] = ep * 0.9985, True
                                log(f"Безубыток SHORT {lbl}")
                                send(f"🛡 *БЕЗУБЫТОК `{lbl}` (SHORT)*: `${pos['stop']:,.2f}`")
                            if price <= ep * (1 - TP_PCT) or price >= pos['stop']:
                                if order(sym, "BUY", "SHORT", amt).get("code") == 0:
                                    pnl = (ep - price) * amt
                                    pos.update({'in_position': False, 'side': None, 'entry_price': 0.0, 'be': False})
                                    state['trades_count'] += 1
                                    state['total_profit_vst'] += pnl
                                    log(f"CLOSE SHORT {lbl}: {pnl:+.2f} VST")
                                    send(f"{'💰 *ТЕЙК*' if pnl > 0 else '🛑 *СТОП*'} SHORT `{lbl}`: `{pnl:+.2f} VST`")
                except Exception as e:
                    print(sym, e)
        time.sleep(60)

def kb():
    m = types.ReplyKeyboardMarkup(resize_keyboard=True)
    m.row("▶️ Старт торговли", "⏸ Стоп торговли")
    m.row("💼 Баланс и позиции", "🧠 Теханализ (EMA + RSI)")
    return m

@bot.message_handler(commands=['start'])
def cmd_start(m):
    state['chat_id'] = m.chat.id
    bot.send_message(m.chat.id, "🧠 *Digital Arbitrage AI — Pro Terminal*\nИндикаторы: `EMA-50 + RSI-14 (15m)`\nРежим: `LONG & SHORT` + `Безубыток`", parse_mode='Markdown', reply_markup=kb())

@bot.message_handler(func=lambda m: m.text == "▶️ Старт торговли")
def cmd_run(m):
    state['chat_id'] = m.chat.id
    state['is_running'] = True
    bot.send_message(m.chat.id, "✅ *Pro-торговля ЗАПУЩЕНА!*", parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "⏸ Стоп торговли")
def cmd_stop(m):
    state['is_running'] = False
    bot.send_message(m.chat.id, "⏸ *Торговля ОСТАНОВЛЕНА.*", parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "💼 Баланс и позиции")
def cmd_bal(m):
    state['chat_id'] = m.chat.id
    try:
        bal = f"{get_bal():,.2f}"
    except Exception as e:
        bal = f"Ошибка ({e})"
    st = "🟢 Работает" if state['is_running'] else "🔴 На паузе"
    lines = []
    for s, c in COINS.items():
        p = state['positions'][s]
        if p['in_position']:
            lines.append(f"• {c['label']}: *{p['side']}* по `${p['entry_price']:,.2f}`")
        else:
            lines.append(f"• {c['label']}: ⚪ Ждёт сигнал (RSI `{p['rsi']}`)")
    bot.send_message(m.chat.id, f"💼 *Демо-счет BingX:*\n• Баланс: `{bal}` VST | {st}\n• Сделок: `{state['trades_count']}` | Прибыль: `{state['total_profit_vst']:+.2f} VST`\n\n" + "\n".join(lines), parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "🧠 Теханализ (EMA + RSI)")
def cmd_ta(m):
    lines = []
    for s, c in COINS.items():
        try:
            price, ema, rsi, trend = calc_ema_rsi(s)
            arrow = "↗️ Рост (ищем LONG)" if trend == "UP" else "↘️ Падение (ищем SHORT)"
            lines.append(f"*{c['label']}* (`${price:,.2f}`)\n  EMA-50: `${ema:,.2f}` | RSI: `{rsi:.1f}`\n  Тренд: {arrow}")
        except Exception as e:
            lines.append(f"*{c['label']}*: ошибка ({e})")
    bot.send_message(m.chat.id, "🧠 *Теханализ 15m свечей:*\n\n" + "\n\n".join(lines), parse_mode='Markdown')

@app.route('/')
def index():
    return "Digital Arbitrage AI Pro Bot is running 24/7!"

@app.route('/api/stats')
def api_stats():
    try:
        bal = get_bal()
    except Exception:
        bal = None
    r = jsonify({"is_running": state['is_running'], "balance_vst": bal, "trades_count": state['trades_count'], "total_profit_vst": round(state['total_profit_vst'], 2), "positions": state['positions'], "logs": state['recent_logs']})
    r.headers.add("Access-Control-Allow-Origin", "*")
    return r

if __name__ == '__main__':
    threading.Thread(target=lambda: app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 10000))), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    bot.infinity_polling(skip_pending=True)
