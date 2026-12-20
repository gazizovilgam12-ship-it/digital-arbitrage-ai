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

state = {
    'chat_id': int(ADMIN_CHAT_ID) if ADMIN_CHAT_ID.isdigit() else None,
    'is_running': True if ADMIN_CHAT_ID.isdigit() else False,
    'buy_drop_pct': 0.003,
    'take_profit_pct': 0.004,
    'stop_loss_pct': 0.010,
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

def sync_positions_from_exchange():
    try:
        data = bingx_request("GET", "/openApi/swap/v2/user/positions", signed=True)
        if data.get("code") == 0:
            active_map = {}
            for item in data.get("data", []):
                sym = item.get("symbol")
                amt = float(item.get("positionAmt", 0))
                if sym in COINS and amt > 0:
                    active_map[sym] = float(item.get("avgPrice", 0))
            for sym in COINS:
                if sym in active_map:
                    state['positions'][sym]['in_position'] = True
                    state['positions'][sym]['entry_price'] = active_map[sym]
                else:
                    state['positions'][sym]['in_position'] = False
                    state['positions'][sym]['entry_price'] = 0.0
    except Exception as e:
        print("Sync error:", e)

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
    sync_positions_from_exchange()
    if state['is_running'] and state['chat_id']:
        open_c = [COINS[s]['label'] for s in COINS if state['positions'][s]['in_position']]
        sync_note = f"\nПодхвачены открытые позиции: `{', '.join(open_c)}`" if open_c else ""
        notify(f"🔄 *Сервер запущен!* Синхронизация с BingX выполнена.{sync_note}")
        add_log("Сервер запущен, позиции синхронизированы.")

    while True:
        if state['is_running']:
            sync_positions_from_exchange()
            for symbol, cfg in COINS.items():
                try:
                    price = get_price(symbol)
                    pos = state['positions'][symbol]
                    amt, lbl = cfg["amount"], cfg["label"]
                    if pos['recent_high'] == 0.0 or price > pos['recent_high']:
                        pos['recent_high'] = price
                    if not pos['in_position']:
                        if price <= pos['recent_high'] * (1 - state['buy_drop_pct']):
                            order = place_market_order(symbol, "BUY", amt)
                            if order.get("code") == 0:
                                pos['in_position'], pos['entry_price'] = True, price
                                add_log(f"BUY {lbl} по ${price:,.2f}")
                                notify(f"🟢 *ДЕМО-ПОКУПКА {lbl}*\nВход: `${price:,.2f}` | Объем: `{amt} {lbl}`\nЦель: `${price*(1+state['take_profit_pct']):,.2f}` | Стоп: `${price*(1-state['stop_loss_pct']):,.2f}`")
                    else:
                        if price >= pos['entry_price'] * (1 + state['take_profit_pct']) or price <= pos['entry_price'] * (1 - state['stop_loss_pct']):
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
    kb.row("⚙️ Настройки стратегии")
    return kb

@bot.message_handler(commands=['start'])
def handle_start(m):
    state['chat_id'] = m.chat.id
    bot.send_message(m.chat.id, "🤖 *Digital Arbitrage AI — Pro*\nСинхронизация с биржей включена.", parse_mode='Markdown', reply_markup=main_keyboard())

@bot.message_handler(func=lambda m: m.text == "⚙️ Настройки стратегии")
def handle_settings_info(m):
    bot.send_message(
        m.chat.id,
        f"⚙️ *Текущие настройки стратегии:*\n"
        f"• Откат для покупки (`drop`): `{state['buy_drop_pct']*100:.2f}%`\n"
        f"• Цель прибыли (`tp`): `{state['take_profit_pct']*100:.2f}%`\n"
        f"• Стоп-лосс (`sl`): `{state['stop_loss_pct']*100:.2f}%`\n\n"
        f"*Как изменить прямо отсюда:*\n"
        f"`/set drop 0.25` — купить при падении на 0.25%\n"
        f"`/set tp 0.5` — продать при росте на 0.5%\n"
        f"`/set sl 1.2` — стоп-лосс при падении на 1.2%",
        parse_mode='Markdown'
    )

@bot.message_handler(commands=['set'])
def handle_set_param(m):
    parts = m.text.split()
    if len(parts) != 3:
        bot.send_message(m.chat.id, "⚠️ Формат: `/set drop 0.3` (или `tp` / `sl`)", parse_mode='Markdown')
        return
    param, val_str = parts[1].lower(), parts[2].replace(',', '.')
    try:
        val = float(val_str) / 100.0
        if val <= 0 or val > 0.5:
            raise ValueError()
        if param == 'drop':
            state['buy_drop_pct'] = val
            name = "Откат для покупки"
        elif param == 'tp':
            state['take_profit_pct'] = val
            name = "Тейк-профит"
        elif param == 'sl':
            state['stop_loss_pct'] = val
            name = "Стоп-лосс"
        else:
            bot.send_message(m.chat.id, "⚠️ Доступные параметры: `drop`, `tp`, `sl`", parse_mode='Markdown')
            return
        add_log(f"Изменен параметр {param} -> {val*100:.2f}%")
        bot.send_message(m.chat.id, f"✅ *{name}* обновлен: `{val*100:.2f}%`", parse_mode='Markdown')
    except Exception:
        bot.send_message(m.chat.id, "⚠️ Укажите число от `0.05` до `50` (например: `/set tp 0.5`)", parse_mode='Markdown')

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
    sync_positions_from_exchange()
    try: bal = f"{get_vst_balance():,.2f}"
    except Exception as e: bal = f"Ошибка ({e})"
    st = "🟢 Работает" if state['is_running'] else "🔴 На паузе"
