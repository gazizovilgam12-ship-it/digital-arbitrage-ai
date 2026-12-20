import os
import time
import hmac
import hashlib
import threading
import requests
import telebot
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
    'positions': {
        sym: {'in_position': False, 'entry_price': 0.0, 'recent_high': 0.0, 'last_price': 0.0}
        for sym in COINS
    }
}

def add_log(msg):
    timestamp = time.strftime("%H:%M:%S")
    state['recent_logs'].insert(0, f"[{timestamp}] {msg}")
    state['recent_logs'] = state['recent_logs'][:15]

def bingx_request(method, path, params=None, signed=False):
    if params is None:
        params = {}
    headers = {"X-BX-APIKEY": BINGX_API_KEY}

    if signed:
        params["timestamp"] = int(time.time() * 1000)
        query_string = "&".join(f"{k}={params[k]}" for k in sorted(params.keys()))
        signature = hmac.new(
            BINGX_SECRET_KEY.encode("utf-8"),
            query_string.encode("utf-8"),
            hashlib.sha256
        ).hexdigest()
        url = f"{BASE_URL}{path}?{query_string}&signature={signature}"
    else:
        query_string = "&".join(f"{k}={params[k]}" for k in params)
        url = f"{BASE_URL}{path}?{query_string}" if query_string else f"{BASE_URL}{path}"

    resp = requests.request(method, url, headers=headers, timeout=10)
    return resp.json()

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
        bal_info = data.get("data", {})
        if isinstance(bal_info, dict) and "balance" in bal_info:
            return float(bal_info['balance'].get('availableMargin', 0))
        if isinstance(bal_info, list) and len(bal_info) > 0:
            return float(bal_info[0].get('availableMargin', 0))
    raise Exception(data.get("msg", str(data)))

def place_market_order(symbol, side, quantity):
    params = {
        "symbol": symbol,
        "side": side,
        "positionSide": "LONG",
        "type": "MARKET",
        "quantity": quantity
    }
    res = bingx_request("POST", "/openApi/swap/v2/trade/order", params, signed=True)
    if res.get("code") == 109400:
        params["positionSide"] = "BOTH"
        res = bingx_request("POST", "/openApi/swap/v2/trade/order", params, signed=True)
    return res

def notify(text):
    print(text)
    if state['chat_id']:
        try:
            bot.send_message(state['chat_id'], text, parse_mode='Markdown')
        except Exception as e:
            print(f"Ошибка отправки в Telegram: {e}")

def trading_loop():
    if state['is_running'] and state['chat_id']:
        notify("🔄 *Сервер запущен!* Автоторговля по BTC, ETH и SOL активна 24/7.")
        add_log("Сервер запущен, автоторговля активна.")

    while True:
        if state['is_running']:
            for symbol, cfg in COINS.items():
                try:
                    current_price = get_price(symbol)
                    pos = state['positions'][symbol]
                    amount = cfg["amount"]
                    label = cfg["label"]

                    if pos['recent_high'] == 0.0 or current_price > pos['recent_high']:
                        pos['recent_high'] = current_price

                    if not pos['in_position']:
                        target_buy = pos['recent_high'] * (1 - BUY_DROP_PCT)
                        if current_price <= target_buy:
                            order = place_market_order(symbol, "BUY", amount)
                            if order.get("code") == 0:
                                pos['in_position'] = True
                                pos['entry_price'] = current_price
                                add_log(f"BUY {label} по ${current_price:,.2f}")
                                notify(
                                    f"🟢 *ДЕМО-ПОКУПКА {label} (LONG)*\n"
                                    f"Цена входа: `${current_price:,.2f}`\n"
                                    f"Объем: `{amount} {label}`\n"
                                    f"Цель прибыли (+0.4%): `${current_price * (1 + TAKE_PROFIT_PCT):,.2f}`\n"
                                    f"Стоп-лосс (-1.0%): `${current_price * (1 - STOP_LOSS_PCT):,.2f}`"
                                )
                            else:
                                add_log(f"Ошибка BUY {label}: {order.get('msg')}")
                    else:
                        take_profit_price = pos['entry_price'] * (1 + TAKE_PROFIT_PCT)
                        stop_loss_price = pos['entry_price'] * (1 - STOP_LOSS_PCT)

                        if current_price >= take_profit_price or current_price <= stop_loss_price:
                            order = place_market_order(symbol, "SELL", amount)
                            if order.get("code") == 0:
                                profit = (current_price - pos['entry_price']) * amount
                                pos['in_position'] = False
                                pos['entry_price'] = 0.0
                                pos['recent_high'] = current_price
                                state['trades_count'] += 1
                                state['total_profit_vst'] += profit

                                is_win = profit >= 0
                                title = "💰 *ДЕМО-ПРОДАЖА (ТЕЙК-ПРОФИТ)*" if is_win else "🛑 *ДЕМО-ПРОДАЖА (СТОП-ЛОСС)*"
                                sign = "+" if is_win else ""
                                add_log(f"SELL {label} по ${current_price:,.2f} ({sign}{profit:.2f} VST)")
                                notify(
                                    f"{title}\n"
                                    f"Монета: `{label}`\n"
                                    f"Цена выхода: `${current_price:,.2f}`\n"
                                    f"Результат: `{sign}{profit:.2f} VST`\n"
                                    f"Всего закрыто сделок: `{state['trades_count']}`"
                                )
                            else:
                                add_log(f"Ошибка SELL {label}: {order.get('msg')}")

                except Exception as e:
                    print(f"Ошибка по {symbol}: {e}")

        time.sleep(60)

def main_keyboard():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("▶️ Старт торговли", "⏸ Стоп торговли")
    kb.row("💼 Баланс и позиции", "📊 Курсы BTC / ETH / SOL")
    return kb

@bot.message_handler(commands=['start'])
def handle_start(message):
    state['chat_id'] = message.chat.id
    bot.send_message(
        message.chat.id,
        f"🤖 *Digital Arbitrage AI — Pro Демо-трейдинг*\n\n"
        f"Ваш Chat ID: `{message.chat.id}`\n"
        f"Активные пары: `BTC`, `ETH`, `SOL` (Тейк: +0.4%, Стоп: -1.0%).",
        parse_mode='Markdown',
        reply_markup=main_keyboard()
    )

@bot.message_handler(func=lambda m: m.text == "▶️ Старт торговли")
def handle_run(message):
    state['chat_id'] = message.chat.id
    if not state['is_running']:
        state['is_running'] = True
        for sym in COINS:
            state['positions'][sym]['recent_high'] = 0.0
        add_log("Торговля запущена вручную.")
        bot.send_message(message.chat.id, "✅ *Автоторговля ЗАПУЩЕНА* по BTC, ETH и SOL!", parse_mode='Markdown')
    else:
        bot.send_message(message.chat.id, "ℹ️ Торговля уже запущена.")

@bot.message_handler(func=lambda m: m.text == "⏸ Стоп торговли")
def handle_stop(message):
    state['is_running'] = False
    add_log("Торговля остановлена вручную.")
    bot.send_message(message.chat.id, "⏸ *Автоторговля ОСТАНОВЛЕНА.*", parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "💼 Баланс и позиции")
def handle_balance(message):
    state['chat_id'] = message.chat.id
    try:
        bal = f"{get_vst_balance():,.2f}"
    except Exception as e:
        bal = f"Ошибка ({e})"

    status_text = "🟢 Работает" if state['is_running'] else "🔴 На паузе"
    pos_lines = []
    for sym, cfg in COINS.items():
        p = state['positions'][sym]
        if p['in_position']:
            pos_lines.append(f"• {cfg['label']}: 🟢 В сделке по `${p['entry_price']:,.2f}`")
        else:
            pos_lines.append(f"• {cfg['label']}: ⚪ Ожидает откат")

    bot.send_message(
        message.chat.id,
        f"💼 *Состояние демо-счета BingX:*\n"
        f"• Доступно: `{bal}` VST\n"
        f"• Статус бота: {status_text}\n"
        f"• Закрыто сделок: `{state['trades_count']}`\n"
        f"• Итоговая прибыль: `{state['total_profit_vst']:+.2f} VST`\n\n"
        f"*Позиции по монетам:*\n" + "\n".join(pos_lines),
        parse_mode='Markdown'
    )

@bot.message_handler(func=lambda m: m.text == "📊 Курсы BTC / ETH / SOL")
def handle_price(message):
    lines = []
    for sym, cfg in COINS.items():
        try:
            price = get_price(sym)
            lines.append(f"• *{cfg['label']}:* `${price:,.2f}`")
        except Exception as e:
