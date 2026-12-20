import os, time, hmac, hashlib, threading, requests, telebot
from telebot import types
from flask import Flask, jsonify

BOT_TOKEN = os.environ.get("BOT_TOKEN")
BINGX_API_KEY = (os.environ.get("BINGX_API_KEY") or "").strip()
BINGX_SECRET_KEY = (os.environ.get("BINGX_SECRET_KEY") or "").strip()
ADMIN_CHAT_ID = (os.environ.get("ADMIN_CHAT_ID") or "").strip()

bot = telebot.TeleBot(BOT_TOKEN)
app = Flask(__name__)
BASE_URL = "".join(["https", "://", "open-api-vst", ".", "bingx", ".", "com"])

COINS = {
    "BTC-USDT": {"amount": 0.002, "label": "BTC"},
    "ETH-USDT": {"amount": 0.05,  "label": "ETH"},
    "SOL-USDT": {"amount": 1.0,   "label": "SOL"},
}

BUY_DROP_PCT = 0.003
TAKE_PROFIT_PCT = 0.004
STOP_LOSS_PCT = 0.010

state = {
    'chat_id': int(ADMIN_CHAT_ID) if ADMIN_CHAT_ID.isdigit() else None,
    'is_running': True if ADMIN_CHAT_ID.isdigit() else False,
    'trades_count': 0,
    'total_profit_vst': 0.0,
    'recent_logs': [],
    'positions': {s: {'in_position': False, 'entry_price': 0.0, 'recent_high': 0.0, 'last_price': 0.0} for s in COINS}
}

def add_log(msg):
    state['recent_logs'].insert(0, f"[{time.strftime('%H:%M:%S')}] {msg}")
    state['recent_logs'] = state['recent_logs'][:15]

def bingx_request(method, path, params=None, signed=False):
    params = params or {}
    headers = {"X-BX-APIKEY": BINGX_API_KEY}
    if signed:
        params["timestamp"] = int(time.time() * 1000)
        qs = "&".join(f"{k}={params[k]}" for k in sorted(params.keys()))
        sig = hmac.new(BINGX_SECRET_KEY.encode(), qs.encode(), hashlib.sha256).hexdigest()
        url = f"{BASE_URL}{path}?{qs}&signature={sig}"
    else:
        qs = "&".join(f"{k}={params[k]}" for k in params)
        url = f"{BASE_URL}{path}?{qs}" if qs else f"{BASE_URL}{path}"
    return requests.request(method, url, headers=headers, timeout=10).json()

def get_price(symbol):
    data = bingx_request("GET", "/openApi/swap/v2/quote/ticker", {"symbol": symbol})
    if data.get("code") == 0:
        price = float(data["data"]["lastPrice"])
        state['positions'][symbol]['last_price'] = price
        return price
    raise Exception(data.get("msg", str(data)))

def get_vst_balance():
    data = bingx_request("GET", "/openApi/swap/v2/user/balance", signed=True)
    if data.get("code") == 0:
        b = data.get("data", {})
        if isinstance(b, dict) and "balance" in b:
            return float(b['balance'].get('availableMargin', 0))
        if isinstance(b, list) and b:
            return float(b[0].get('availableMargin', 0))
    raise Exception(data.get("msg", str(data)))

def place_market_order(symbol, side, quantity):
    params = {"symbol": symbol, "side": side, "positionSide": "LONG", "type": "MARKET", "quantity": quantity}
    res = bingx_request("POST", "/openApi/swap/v2/trade/order", params, signed=True)
    if res.get("code") == 109400:
        params["positionSide"] = "BOTH"
        res = bingx_request("POST", "/openApi/swap/v2/trade/order", params, signed=True)
    return res

def notify(text):
    if state['chat_id']:
        try:
            bot.send_message(state['chat_id'], text, parse_mode='Markdown')
        except Exception as e:
            print(e)

def trading_loop():
    if state['is_running'] and state['chat_id']:
        notify("🔄 *Сервер запущен!* Автоторговля по BTC, ETH и SOL активна 24/7.")
        add_log("Сервер запущен, автоторговля активна.")
    while True:
        if state['is_running']:
            for symbol, cfg in COINS.items():
                try:
                    price = get_price(symbol)
                    pos = state['positions'][symbol]
                    amt, lbl = cfg["amount"], cfg["label"]
                    if pos['recent_high'] == 0.0 or price > pos['recent_high']:
                        pos['recent_high'] = price
                    if not pos['in_position']:
                        if price <= pos['recent_high'] * (1 - BUY_DROP_PCT):
                            order = place_market_order(symbol, "BUY", amt)
                            if order.get("code") == 0:
                                pos['in_position'], pos['entry_price'] = True, price
                                add_log(f"BUY {lbl} по ${price:,.2f}")
                                notify(f"🟢 *ДЕМО-ПОКУПКА {lbl}*\nВход: `${price:,.2f}` | Объем: `{amt} {lbl}`\nЦель: `${price*(1+TAKE_PROFIT_PCT):,.2f}` | Стоп: `${price*(1-STOP_LOSS_PCT):,.2f}`")
                    else:
                        if price >= pos['entry_price'] * (1 + TAKE_PROFIT_PCT) or price <= pos['entry_price'] * (1 - STOP_LOSS_PCT):
                            order = place_market_order(symbol, "SELL", amt)
                            if order.get("code") == 0:
                                profit = (price - pos['entry_price']) * amt
                                pos['in_position'], pos['entry_price'], pos['recent_high'] = False, 0.0, price
                                state['trades_count'] += 1
                                state['total_profit_vst'] += profit
                                title = "💰 *ТЕЙК-ПРОФИТ*" if profit >= 0 else "🛑 *СТОП-ЛОСС*"
                                add_log(f"SELL {lbl} по ${price:,.2f} ({profit:+.2f} VST)")
                                notify(f"{title} `{lbl}`\nВыход: `${price:,.2f}` | Итог: `{profit:+.2f} VST`\nСделок: `{state['trades_count']}`")
                except Exception as e:
                    print(symbol, e)
        time.sleep(60)

def main_keyboard():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("▶️ Старт торговли", "⏸ Стоп торговли")
    kb.row("💼 Баланс и позиции", "📊 Курсы BTC / ETH / SOL")
    return kb

@bot.message_handler(commands=['start'])
def handle_start(m):
    state['chat_id'] = m.chat.id
    bot.send_message(m.chat.id, f"🤖 *Digital Arbitrage AI — Pro*\nChat ID: `{m.chat.id}`\nМонеты: `BTC`, `ETH`, `SOL`", parse_mode='Markdown', reply_markup=main_keyboard())

@bot.message_handler(func=lambda m: m.text == "▶️ Старт торговли")
def handle_run(m):
    state['chat_id'] = m.chat.id
    state['is_running'] = True
    for s in COINS: state['positions'][s]['recent_high'] = 0.0
    add_log("Торговля запущена.")
    bot.send_message(m.chat.id, "✅ *Автоторговля ЗАПУЩЕНА* по BTC, ETH и SOL!", parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "⏸ Стоп торговли")
def handle_stop(m):
    state['is_running'] = False
    add_log("Торговля остановлена.")
    bot.send_message(m.chat.id, "⏸ *Автоторговля ОСТАНОВЛЕНА.*", parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "💼 Баланс и позиции")
def handle_balance(m):
    state['chat_id'] = m.chat.id
    try: bal = f"{get_vst_balance():,.2f}"
    except Exception as e: bal = f"Ошибка ({e})"
    st = "🟢 Работает" if state['is_running'] else "🔴 На паузе"
    lines = [f"• {c['label']}: {'🟢 В сделке по $'+str(round(state['positions'][s]['entry_price'],2)) if state['positions'][s]['in_position'] else '⚪ Ожидает откат'}" for s, c in COINS.items()]
    bot.send_message(m.chat.id, f"💼 *Демо-счет BingX:*\n• Доступно: `{bal}` VST\n• Статус: {st}\n• Сделок: `{state['trades_count']}` | Прибыль: `{state['total_profit_vst']:+.2f} VST`\n\n" + "\n".join(lines), parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "📊 Курсы BTC / ETH / SOL")
def handle_price(m):
    lines = []
    for s, c in COINS.items():
        try: lines.append(f"• *{c['label']}:* `${get_price(s):,.2f}`")
        except Exception as e: lines.append(f"• *{c['label']}:* ошибка ({e})")
    bot.send_message(m.chat.id, "📈 *Цены BingX:*\n" + "\n".join(lines), parse_mode='Markdown')

@app.route('/')
def index(): return "Digital Arbitrage AI Bot is running 24/7!"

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
