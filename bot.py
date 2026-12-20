import os, time, threading, telebot
from flask import Flask
from strategy import bingx_req
from ui import get_keyboard, format_analytics, format_ta, make_stats_json
from engine import sync_positions, run_engine

BOT_TOKEN = os.environ.get("BOT_TOKEN")
KEY = (os.environ.get("BINGX_API_KEY") or "").strip()
SEC = (os.environ.get("BINGX_SECRET_KEY") or "").strip()
ADMIN = (os.environ.get("ADMIN_CHAT_ID") or "").strip()
MODE = (os.environ.get("TRADING_MODE") or "DEMO").strip().upper()
UNIT = "USDT" if MODE == "REAL" else "VST"

bot = telebot.TeleBot(BOT_TOKEN)
app = Flask(__name__)

COINS = {
    "BTC-USDT": {"amount": 0.002, "label": "BTC"},
    "ETH-USDT": {"amount": 0.05,  "label": "ETH"},
    "SOL-USDT": {"amount": 1.0,   "label": "SOL"},
}
CFG = {'sl': 0.008, 'tp': 0.016, 'be': 0.007, 'atr': 0.22}

state = {
    'chat_id': int(ADMIN) if ADMIN.isdigit() else None,
    'is_running': True if ADMIN.isdigit() else False,
    'trades_count': 0, 'wins': 0, 'losses': 0,
    'total_profit': 0.0, 'daily_trades': 0, 'daily_profit': 0.0,
    'last_report_date': "", 'coin_stats': {'BTC': 0.0, 'ETH': 0.0, 'SOL': 0.0},
    'recent_logs': [],
    'positions': {s: {'in_position': False, 'side': None, 'entry_price': 0.0, 'stop': 0.0, 'be': False, 'last_price': 0.0, 'rsi': 50.0, 'atr': 0.0} for s in COINS}
}

def log(msg):
    state['recent_logs'].insert(0, f"[{time.strftime('%H:%M:%S')}] {msg}")
    state['recent_logs'] = state['recent_logs'][:20]

def get_bal():
    d = bingx_req(KEY, SEC, "GET", "/openApi/swap/v2/user/balance", signed=True, mode=MODE)
    if d.get("code") == 0:
        b = d.get("data", {})
        if isinstance(b, dict) and "balance" in b: return float(b['balance'].get('availableMargin', 0))
        if isinstance(b, list) and b: return float(b[0].get('availableMargin', 0))
    raise Exception(d.get("msg", str(d)))

def order(symbol, side, direction, qty):
    p = {"symbol": symbol, "side": side, "positionSide": direction, "type": "MARKET", "quantity": qty}
    r = bingx_req(KEY, SEC, "POST", "/openApi/swap/v2/trade/order", p, signed=True, mode=MODE)
    if r.get("code") == 109400:
        p["positionSide"] = "BOTH"
        r = bingx_req(KEY, SEC, "POST", "/openApi/swap/v2/trade/order", p, signed=True, mode=MODE)
    return r

def send(txt):
    if state['chat_id']:
        try: bot.send_message(state['chat_id'], txt, parse_mode='Markdown')
        except Exception as e: print(e)

@bot.message_handler(commands=['start'])
def cmd_start(m):
    state['chat_id'] = m.chat.id
    bot.send_message(m.chat.id, f"🧠 *Digital Arbitrage AI — Pro v2.2 ({MODE})*", parse_mode='Markdown', reply_markup=get_keyboard())

@bot.message_handler(func=lambda m: m.text == "▶️ Старт торговли")
def cmd_run(m):
    state['chat_id'], state['is_running'] = m.chat.id, True
    bot.send_message(m.chat.id, "✅ *Pro-торговля ЗАПУЩЕНА!*", parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "⏸ Стоп торговли")
def cmd_stop(m):
    state['is_running'] = False
    bot.send_message(m.chat.id, "⏸ *Торговля ОСТАНОВЛЕНА.*", parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "💼 Баланс и позиции")
def cmd_bal(m):
    state['chat_id'] = m.chat.id
    sync_positions(state, COINS, KEY, SEC, MODE, CFG['sl'])
    try: bal = f"{get_bal():,.2f}"
    except Exception as e: bal = f"Ошибка ({e})"
    st = "🟢 Работает" if state['is_running'] else "🔴 На паузе"
    lines = [f"• {c['label']}: *{state['positions'][s]['side']}* по `${state['positions'][s]['entry_price']:,.2f}`" if state['positions'][s]['in_position'] else f"• {c['label']}: ⚪ Ждёт (RSI `{state['positions'][s]['rsi']}`, ATR `{state['positions'][s]['atr']}%`)" for s, c in COINS.items()]
    bot.send_message(m.chat.id, f"💼 *Счёт BingX ({MODE}):*\n• Баланс: `{bal}` {UNIT} | {st}\n• Сделок: `{state['trades_count']}` | Прибыль: `{state['total_profit']:+.2f} {UNIT}`\n\n" + "\n".join(lines), parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "🧠 Теханализ (EMA + RSI + ATR)")
def cmd_ta(m):
    bot.send_message(m.chat.id, format_ta(COINS, MODE, CFG['atr']), parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "📈 Аналитика и Winrate")
def cmd_stats(m):
    bot.send_message(m.chat.id, format_analytics(state, UNIT), parse_mode='Markdown')

@app.route('/')
def index():
    return f"Digital Arbitrage AI Pro v2.2 ({MODE}) is running 24/7!"

@app.route('/api/stats')
def api_stats():
    return make_stats_json(state, get_bal)

threading.Thread(target=lambda: app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 10000))), daemon=True).start()
threading.Thread(target=run_engine, args=(state, COINS, KEY, SEC, MODE, UNIT, CFG, order, send, get_bal, log), daemon=True).start()
bot.infinity_polling(skip_pending=True)
