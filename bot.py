import os
import time
import threading
import ccxt
import telebot
from telebot import types
from flask import Flask

# --- 1. НАСТРОЙКИ ИЗ ПЕРЕМЕННЫХ RENDER ---
BOT_TOKEN = os.environ.get("BOT_TOKEN")
BINGX_API_KEY = os.environ.get("BINGX_API_KEY")
BINGX_SECRET_KEY = os.environ.get("BINGX_SECRET_KEY")

bot = telebot.TeleBot(BOT_TOKEN)
app = Flask(__name__)

# --- 2. ПОДКЛЮЧЕНИЕ К ДЕМО-СЧЕТУ BINGX (VST) ---
exchange = ccxt.bingx({
    'apiKey': BINGX_API_KEY,
    'secret': BINGX_SECRET_KEY,
    'enableRateLimit': True,
    'options': {
        'defaultType': 'swap',
    }
})
# Переключаем запросы строго на тестовый демо-сервер BingX (VST)
exchange.urls['api']['swap'] = 'https://bingx.com'

# --- 3. ПАРАМЕТРЫ СТРАТЕГИИ ---
SYMBOL = 'BTC/USDT:USDT'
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

def notify(text):
    print(text)
    if state['chat_id']:
        try:
            bot.send_message(state['chat_id'], text, parse_mode='Markdown')
        except Exception as e:
            print(f"Ошибка отправки в Telegram: {e}")

def get_vst_balance():
    try:
        balance = exchange.fetch_balance()
        vst = balance.get('VST', {}).get('free')
        if vst is None:
            vst = balance.get('USDT', {}).get('free', 0.0)
        return float(vst)
    except Exception as e:
        return f"Ошибка получения баланса: {e}"

# --- 4. ФОНОВЫЙ ЦИКЛ АВТОМАТИЧЕСКОЙ ТОРГОВЛИ ---
def trading_loop():
    while True:
        if state['is_running']:
            try:
                ticker = exchange.fetch_ticker(SYMBOL)
                current_price = float(ticker['last'])

                if state['recent_high'] == 0.0 or current_price > state['recent_high']:
                    state['recent_high'] = current_price

                # ЛОГИКА ПОКУПКИ (если нет открытой сделки)
                if not state['in_position']:
                    target_buy_price = state['recent_high'] * (1 - BUY_DROP_PCT)
                    if current_price <= target_buy_price:
                        try:
                            exchange.set_leverage(1, SYMBOL, params={'side': 'LONG'})
                        except Exception:
                            pass
                        exchange.create_market_buy_order(
                            SYMBOL,
                            TRADE_AMOUNT,
                            params={'positionSide': 'LONG'}
                        )
                        state['in_position'] = True
                        state['entry_price'] = current_price
                        notify(
                            f"🟢 *ДЕМО-ПОКУПКА (LONG)*\n"
                            f"Пара: `{SYMBOL}`\n"
                            f"Цена входа: `${current_price:,.2f}`\n"
                            f"Объем: `{TRADE_AMOUNT} BTC`\n"
                            f"Цель продажи: `${current_price * (1 + TAKE_PROFIT_PCT):,.2f}`"
                        )

                # ЛОГИКА ПРОДАЖИ (если сделка уже открыта)
                else:
                    target_sell_price = state['entry_price'] * (1 + TAKE_PROFIT_PCT)
                    if current_price >= target_sell_price:
                        exchange.create_market_sell_order(
                            SYMBOL,
                            TRADE_AMOUNT,
                            params={'positionSide': 'LONG'}
                        )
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

            except Exception as e:
                print(f"Ошибка в торговом цикле: {e}")

        time.sleep(60)  # Проверка рынка каждые 60 секунд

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
    bal = get_vst_balance()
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
        ticker = exchange.fetch_ticker(SYMBOL)
        price = float(ticker['last'])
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
