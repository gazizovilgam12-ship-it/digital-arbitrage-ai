import os
import time
import hmac
import hashlib
import threading
import requests
import telebot
from telebot import types
from flask import Flask

# --- 1. НАСТРОЙКИ ИЗ ПЕРЕМЕННЫХ RENDER ---
BOT_TOKEN = os.environ.get("BOT_TOKEN")
BINGX_API_KEY = (os.environ.get("BINGX_API_KEY") or "").strip()
BINGX_SECRET_KEY = (os.environ.get("BINGX_SECRET_KEY") or "").strip()

bot = telebot.TeleBot(BOT_TOKEN)
app = Flask(__name__)

# Официальный адрес демо-сервера BingX (VST)
BASE_URL = "https://bingx.com"

# --- 2. ПАРАМЕТРЫ СТРАТЕГИИ ---
SYMBOL = "BTC-USDT"
TRADE_AMOUNT = 0.002       # Объем одной сделки в BTC (~180-200 виртуальных USDT)
BUY_DROP_PCT = 0.003       # Покупаем при падении цены на 0.3% от локального максимума
TAKE_PROFIT_PCT = 0.004    # Продаем с прибылью при росте на 0.4% от цены покупки

state = {
    'chat_id': None,
    'is_running': False,
    'in_position': False,
    'entry_price': 0.0,
    'recent_high': 0.0,
    'trades_count': 0,
    'total_profit_vst': 0.0
}

# --- 3. ФУНКЦИИ ЗАПРОСОВ К ДЕМО-API BINGX ---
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

def get_btc_price():
    data = bingx_request("GET", "/openApi/swap/v2/quote/ticker", {"symbol": SYMBOL})
    if data.get("code") == 0:
        return float(data["data"]["lastPrice"])
    raise Exception(data.get("msg", str(data)))

def get_vst_balance():
    data = bingx_request("GET", "/openApi/swap/v2/user/balance", signed=True)
    if data.get("code") == 0:
        bal_info = data.get("data", {})
        if isinstance(bal_info, dict) and "balance" in bal_info:
            return f"{float(bal_info['balance'].get('availableMargin', 0)):,.2f}"
        if isinstance(bal_info, list) and len(bal_info) > 0:
            return f"{float(bal_info[0].get('availableMargin', 0)):,.2f}"
    return f"Ошибка: {data.get('msg', data)}"

def place_market_order(side, quantity):
    params = {
        "symbol": SYMBOL,
        "side": side,
        "positionSide": "LONG",
        "type": "MARKET",
        "quantity": quantity
    }
    res = bingx_request("POST", "/openApi/swap/v2/trade/order", params, signed=True)
    # Если на аккаунте включен односторонний режим позиций, повторяем с positionSide=BOTH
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

# --- 4. ФОНОВЫЙ ЦИКЛ АВТОМАТИЧЕСКОЙ ТОРГОВЛИ ---
def trading_loop():
    while True:
        if state['is_running']:
            try:
                current_price = get_btc_price()

                if state['recent_high'] == 0.0 or current_price > state['recent_high']:
                    state['recent_high'] = current_price

                # ЛОГИКА ПОКУПКИ
                if not state['in_position']:
                    target_buy_price = state['recent_high'] * (1 - BUY_DROP_PCT)
                    if current_price <= target_buy_price:
                        order = place_market_order("BUY", TRADE_AMOUNT)
                        if order.get("code") == 0:
                            state['in_position'] = True
                            state['entry_price'] = current_price
                            notify(
                                f"🟢 *ДЕМО-ПОКУПКА (LONG)*\n"
                                f"Пара: `{SYMBOL}`\n"
                                f"Цена входа: `${current_price:,.2f}`\n"
                                f"Объем: `{TRADE_AMOUNT} BTC`\n"
                                f"Цель продажи: `${current_price * (1 + TAKE_PROFIT_PCT):,.2f}`"
                            )
                        else:
                            notify(f"⚠️ Ошибка демо-покупки: `{order.get('msg', order)}`")

                # ЛОГИКА ПРОДАЖИ
                else:
                    target_sell_price = state['entry_price'] * (1 + TAKE_PROFIT_PCT)
                    if current_price >= target_sell_price:
                        order = place_market_order("SELL", TRADE_AMOUNT)
                        if order.get("code") == 0:
                            profit = (current_price - state['entry_price']) * TRADE_AMOUNT
                            state['in_position'] = False
                            state['entry_price'] = 0.0
                            state['recent_high'] = current_price
                            state['trades_count'] += 1
                            state['total_profit_vst'] += profit
                            notify(
                                f"💰 *ДЕМО-ПРОДАЖА (ПРИБЫЛЬ ЗАФИКСИРОВАНА)*\n"
                                f"Цена выхода: `${current_price:,.2f}`\n"
                                f"Прибыль за сделку: `+{profit:.2f} VST`\n"
                                f"Всего закрыто сделок: `{state['trades_count']}`"
                            )
                        else:
                            notify(f"⚠️ Ошибка демо-продажи: `{order.get('msg', order)}`")

            except Exception as e:
                print(f"Ошибка в торговом цикле: {e}")

        time.sleep(60)

# --- 5. КОМАНДЫ И КНОПКИ TELEGRAM ---
def main_keyboard():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("▶️ Старт торговли", "⏸ Стоп торговли")
    kb.row("💼 Баланс и статус", "📊 Текущая цена BTC")
    return kb

@bot.message_handler(commands=['start'])
def handle_start(message):
    state['chat_id'] = message.chat.id
    bot.send_message(
        message.chat.id,
        "🤖 *Digital Arbitrage AI — Демо-трейдинг (BingX VST)*\n\n"
        "Чат привязан для уведомлений о сделках.\n"
        "Используйте кнопки ниже для управления роботом:",
        parse_mode='Markdown',
        reply_markup=main_keyboard()
    )

@bot.message_handler(func=lambda m: m.text == "▶️ Старт торговли")
def handle_run(message):
    state['chat_id'] = message.chat.id
    if not state['is_running']:
        state['is_running'] = True
        state['recent_high'] = 0.0
        bot.send_message(message.chat.id, "✅ *Автоторговля ЗАПУЩЕНА!* Бот анализирует рынок каждую минуту.", parse_mode='Markdown')
    else:
        bot.send_message(message.chat.id, "ℹ️ Торговля уже запущена.")

@bot.message_handler(func=lambda m: m.text == "⏸ Стоп торговли")
def handle_stop(message):
    state['is_running'] = False
    bot.send_message(message.chat.id, "⏸ *Автоторговля ОСТАНОВЛЕНА.*", parse_mode='Markdown')

@bot.message_handler(func=lambda m: m.text == "💼 Баланс и статус")
def handle_balance(message):
    state['chat_id'] = message.chat.id
    try:
        bal = get_vst_balance()
    except Exception as e:
        bal = f"Ошибка: {e}"
    status_text = "🟢 Работает" if state['is_running'] else "🔴 На паузе"
    pos_text = f"Открыта по ${state['entry_price']:,.2f}" if state['in_position'] else "Нет открытой сделки"
    bot.send_message(
        message.chat.id,
        f"💼 *Состояние демо-счета BingX:*\n"
        f"• Доступно: `{bal}` VST\n"
        f"• Статус бота: {status_text}\n"
        f"• Позиция: {pos_text}\n"
        f"• Закрыто сделок: `{state['trades_count']}`\n"
        f"• Итоговая прибыль: `{state['total_profit_vst']:.2f} VST`",
        parse_mode='Markdown'
    )

@bot.message_handler(func=lambda m: m.text == "📊 Текущая цена BTC")
def handle_price(message):
    try:
        price = get_btc_price()
        bot.send_message(message.chat.id, f"📈 Текущая цена BTC/USDT: `${price:,.2f}`", parse_mode='Markdown')
    except Exception as e:
        bot.send_message(message.chat.id, f"⚠️ Ошибка запроса цены: `{e}`", parse_mode='Markdown')

# --- 6. ВЕБ-СЕРВЕР ДЛЯ RENDER + UPTIMEROBOT ---
@app.route('/')
def index():
    return "Digital Arbitrage AI Bot is running 24/7!"

def run_flask():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)

if __name__ == '__main__':
    threading.Thread(target=run_flask, daemon=True).start()
    threading.Thread(target=trading_loop, daemon=True).start()
    bot.infinity_polling(skip_pending=True)
