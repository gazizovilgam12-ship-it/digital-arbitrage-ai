import os
import threading
from flask import Flask
import telebot
from telebot import types

TOKEN = os.environ.get("BOT_TOKEN")
SITE_URL = "https://onrender.com"
SITE_URL = "https://onrender.com"
bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)

@app.route('/')
def home():
    return "Bot is running!"

def run_web():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)

@bot.message_handler(commands=['start'])
def send_welcome(message):
    markup = types.InlineKeyboardMarkup()
    btn_site = types.InlineKeyboardButton("🌐 Открыть сайт", url=SITE_URL)
    btn_scan = types.InlineKeyboardButton("🔍 Поиск связок", callback_data="scan")
    markup.add(btn_site)
    markup.add(btn_scan)

    bot.send_message(
        message.chat.id,
        "👋 *Добро пожаловать в Digital Arbitrage AI!*\n\n"
        "Выберите действие ниже:",
        parse_mode="Markdown",
        reply_markup=markup
    )

@bot.callback_query_handler(func=lambda call: call.data == "scan")
def handle_scan(call):
    bot.answer_callback_query(call.id)
    bot.send_message(
        call.message.chat.id,
        "📊 *Найдена связка:*\n\n"
        "• Покупка: *Plati.Market* — 850 ₽\n"
        "• Продажа: *FunPay* — 990 ₽\n"
        "• Профит: *+140 ₽*",
        parse_mode="Markdown"
    )

if __name__ == "__main__":
    threading.Thread(target=run_web).start()
    bot.infinity_polling()
