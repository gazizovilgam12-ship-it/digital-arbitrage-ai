import os
import threading
import requests
from bs4 import BeautifulSoup
from flask import Flask
import telebot
from telebot import types

TOKEN = os.environ.get("BOT_TOKEN")
SITE_URL = "https://digital-arbitrage-ai." + "onrender.com"

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__)

@app.route('/')
def home():
    return "Bot is running!"

def run_web():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)

def search_plati(query):
    url = "https://plati." + "market/search/" + requests.utils.quote(query)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    try:
        r = requests.get(url, headers=headers, timeout=10)
        soup = BeautifulSoup(r.text, "html.parser")
        items = soup.select(".goods-list-item, .product-item, table.goods-table tr")
        
        results = []
        for item in items:
            title_el = item.select_one("a[href*='/itm/']")
            price_el = item.select_one(".price, .goods-price, td.price")
            if title_el and price_el:
                name = title_el.get_text(strip=True)[:45]
                price = price_el.get_text(strip=True)
                href = title_el.get("href", "")
                if href.startswith("/"):
                    href = "https://plati." + "market" + href
                results.append(f"• {price} — {name}\n{href}")
            if len(results) >= 5:
                break

        if not results:
            return f"🔎 Прямой поиск по запросу «{query}» на Plati.Market:\n{url}"

        return f"🔎 Реальные цены на Plati.Market («{query}»):\n\n" + "\n\n".join(results)
    except Exception as e:
        return f"Ошибка поиска: {e}"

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
        "👋 Digital Arbitrage AI — Сканер цен\n\n"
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
    msg = bot.send_message(message.chat.id, "⏳ Проверяю актуальные цены...")
    result = search_plati(message.text)
    bot.edit_message_text(result, message.chat.id, msg.message_id, disable_web_page_preview=True)

if __name__ == "__main__":
    threading.Thread(target=run_web).start()
    bot.infinity_polling()
