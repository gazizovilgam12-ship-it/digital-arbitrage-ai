import os
import threading
import requests
from flask import Flask
import telebot
from telebot import types

TOKEN = os.environ.get("BOT_TOKEN")
SITE_URL = "https://onrender.com"

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)

@app.route('/')
def home():
    return "Bot is running!"

def run_web():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)

def search_plati(query):
        url = "https://api." + "digiseller.ru/api/shop/search"
    headers = {"Accept": "application/json"}
    params = {
        "q": query,
        "lang": "ru-RU",
        "rows": 5,
        "order": "price_asc",
        "currency": "RUR"
    }
    try:
        r = requests.get(url, params=params, headers=headers, timeout=10)
        if r.status_code != 200:
            return f"Сервер каталога временно недоступен (код {r.status_code})."
        res = r.json()
        items = res.get("products") or res.get("product") or []
        if not items:
            return f"По запросу «{query}» ничего не найдено."
        
        text = f"🔎 Реальные цены на Plati.Market («{query}»):\n\n"
        for item in items[:5]:
            name = str(item.get("name", "Товар"))[:45]
            price = item.get("price_rub") or item.get("price") or "?"
            item_id = item.get("id")
            link = f"https://plati.market/itm/{item_id}"
            text += f"• {price} ₽ — {name}\n{link}\n\n"
        return text
    except Exception as e:
        return f"Не удалось получить данные: {e}"

@bot.message_handler(commands=['start'])
def send_welcome(message):
    markup = types.InlineKeyboardMarkup()
    btn_site = types.InlineKeyboardButton("🌐 Открыть сайт", url=SITE_URL)
    btn_robux = types.InlineKeyboardButton("💎 Найти Robux", callback_data="q_Robux")
    btn_steam = types.InlineKeyboardButton("🎮 Найти Steam", callback_data="q_Steam")
    markup.add(btn_site)
    markup.add(btn_robux, btn_steam)

    bot.send_message(
        message.chat.id,
        "👋 Digital Arbitrage AI — Легальный сканер\n\n"
        "Подключен каталог Plati.Market.\n"
        "Нажми кнопку ниже или напиши название любой игры или валюты:",
        reply_markup=markup
    )

@bot.callback_query_handler(func=lambda call: call.data.startswith("q_"))
def handle_quick_search(call):
    bot.answer_callback_query(call.id, "Ищу актуальные цены...")
    query = call.data.replace("q_", "")
    result = search_plati(query)
    bot.send_message(call.message.chat.id, result, disable_web_page_preview=True)

@bot.message_handler(func=lambda message: True)
def handle_text_search(message):
    msg = bot.send_message(message.chat.id, "⏳ Проверяю реальные цены в каталоге...")
    result = search_plati(message.text)
    bot.edit_message_text(result, message.chat.id, msg.message_id, disable_web_page_preview=True)

if __name__ == "__main__":
    threading.Thread(target=run_web).start()
    bot.infinity_polling()
