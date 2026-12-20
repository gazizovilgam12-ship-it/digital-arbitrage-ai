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

STOP_LOSS_PCT = 0.008      # Стоп-лосс: -0.8%
TAKE_PROFIT_PCT = 0.016    # Тейк-профит: +1.6% (соотношение 1:2)
BREAKEVEN_TRIGGER = 0.007  # При +0.7% переносим стоп в безубыток (+0.15%)

state = {
    'chat_id': int(ADMIN_CHAT_ID) if ADMIN_CHAT_ID.isdigit() else None,
    'is_running': True if ADMIN_CHAT_ID.isdigit() else False,
    'trades_count': 0,
    'total_profit_vst': 0.0,
    'recent_logs': [],
    'positions': {
        s: {'in_position': False, 'side': None, 'entry_price': 0.0, 'stop_price': 0.0, 'breakeven': False, 'last_price': 0.0, 'rsi': 50.0, 'trend': '—'}
        for s in COINS
    }
}

def add_log(msg):
    state['recent_logs'].insert(0, f"[{time.strftime('%H:%M:%S')}] {msg}")
    state['recent_logs'] = state['recent_logs'][:20]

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

def get_indicators(symbol):
    data = bingx_request("GET", "/openApi/swap/v2/quote/klines", {"symbol": symbol, "interval": "15m", "limit": 65})
    if data.get("code") != 0 or not data.get("data"):
        raise Exception(data.get("msg", "Ошибка свечей"))
    candles = sorted(data["data"], key=lambda x: int(x["time"]))
    closes = [float(c["close"]) for c in candles]
    price = closes[-1]

    # Расчет EMA-50 (фильтр тренда)
    k = 2 / (50 + 1)
    ema = closes[0]
    for c in closes[1:]:
        ema = c * k + ema * (1 - k)

    # Расчет RSI-14 (индекс относительной силы)
    deltas = [closes[i] - closes[i - 1] for i in range(-14, 0)]
    gains = sum(d for d in deltas if d > 0) / 14
    losses = sum(-d for d in deltas if d < 0) / 14
    rsi = 100.0 if losses == 0 else 100.0 - (100.0 / (1.0 + gains / losses))

    trend = "UP" if price > ema else "DOWN"
    pos = state['positions'][symbol]
    pos['last_price'], pos['rsi'], pos['trend'] = price, round(rsi, 1), trend
    return price, ema, rsi, trend

def get_vst_balance():
    data = bingx_request("GET", "/openApi/swap/v2/user/balance", signed=True)
    if data.get("code") == 0:
        b = data.get("data", {})
        if isinstance(b, dict) and "balance" in b:
            return float(b['balance'].get('availableMargin', 0))
        if isinstance(b, list) and b:
            return float(b[0].get('availableMargin', 0))
    raise Exception(data.get("msg", str(data)))

def open_position(symbol, direction, quantity):
    side = "BUY" if direction == "LONG" else "SELL"
    params = {"symbol": symbol, "side": side, "positionSide": direction, "type": "MARKET", "quantity": quantity}
    res = bingx_request("POST", "/openApi/swap/v2/trade/order", params, signed=True)
    if res.get("code") == 109400:
        params["positionSide"] = "BOTH"
        res = bingx_request("POST", "/openApi/swap/v2/trade/order", params, signed=True)
    return res

def close_position(symbol, direction, quantity):
    side = "SELL" if direction == "LONG" else "BUY"
    params = {"symbol": symbol, "side": side, "positionSide": direction, "type": "MARKET", "quantity": quantity}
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
        notify("🧠 *Pro-алгоритм запущен!*\nСтратегия: `EMA-50 + RSI-14 (15m)`\nРежим: `LONG & SHORT` | Риск/Прибыль: `1:2` + `Безубыток`.")
        add_log("Pro-алгоритм (EMA-50 + RSI-14) активирован.")

    while True:
        if state['is_running']:
            for symbol, cfg in COINS.items():
                try:
                    price, ema, rsi, trend = get_indicators(symbol)
                    pos = state['positions'][symbol]
                    amt, lbl = cfg["amount"], cfg["label"]

                    if not pos['in_position']:
                        # СИГНАЛ LONG: Восходящий тренд + перепроданность по RSI
                        if trend == "UP" and rsi <= 42.0:
                            order = open_position(symbol, "LONG", amt)
                            if order.get("code") == 0:
                                pos.update({'in_position': True, 'side': 'LONG', 'entry_price': price, 'stop_price': price * (1 - STOP_LOSS_PCT), 'breakeven': False})
                                add_log(f"LONG {lbl} по ${price:,.2f} (RSI {rsi:.1f})")
                                notify(f"🟢 *PRO-ВХОД LONG `{lbl}`*\nЦена: `${price:,.2f}` | RSI: `{rsi:.1f}` (Тренд ↗️)\nТейк (+1.6%): `${price*(1+TAKE_PROFIT_PCT):,.2f}`\nСтоп (-0.8%): `${pos['stop_price']:,.2f}`")

                        # СИГНАЛ SHORT: Нисходящий тренд + перекупленность по RSI
                        elif trend == "DOWN" and rsi >= 58.0:
                            order = open_position(symbol, "SHORT", amt)
                            if order.get("code") == 0:
                                pos.update({'in_position': True, 'side': 'SHORT', 'entry_price': price, 'stop_price': price * (1 + STOP_LOSS_PCT), 'breakeven': False})
                                add_log(f"SHORT {lbl} по ${price:,.2f} (RSI {rsi:.1f})")
                                notify(f"🔴 *PRO-ВХОД SHORT `{lbl}`*\nЦена: `${price:,.2f}` | RSI: `{rsi:.1f}` (Тренд ↘️)\nТейк (+1.6%): `${price*(1-TAKE_PROFIT_PCT):,.2f}`\nСтоп (-0.8%): `${pos['stop_price']:,.2f}`")

                    else:
                        entry = pos['entry_price']
                        if pos['side'] == 'LONG':
                            pnl_pct = (price - entry) / entry
                            if not pos['breakeven'] and pnl_pct >= BREAKEVEN_TRIGGER:
                                pos['stop_price'] = entry * 1.0015
                                pos['breakeven'] = True
                                add_log(f"Безубыток LONG {lbl} -> ${pos['stop_price']:,.2f}")
                                notify(f"🛡 *БЕЗУБЫТОК `{lbl}` (LONG)*\nСтоп перенесён в плюс: `${pos['stop_price']:,.2f}`")

                            if price >= entry * (1 + TAKE_PROFIT_PCT) or price <= pos['stop_price']:
                                order = close_position(symbol, "LONG", amt)
                                if order.get("code") == 0:
                                    profit = (price - entry) * amt
                                    pos.update({'in_position': False, 'side': None, 'entry_price': 0.0, 'breakeven': False})
                                    state['trades_count'] += 1
                                    state['total_profit_vst'] += profit
                                    tag = "💰 *ТЕЙК-ПРОФИТ*" if profit > 0 else "🛑 *СТОП-ЛОСС*"
                                    add_log(f"CLOSE LONG {lbl} (${price:,.2f}): {profit:+.2f} VST")
                                    notify(f"{tag} LONG `{lbl}`\nВыход: `${price:,.2f}` | Результат: `{profit:+.2f} VST`")

                        elif pos['side'] == 'SHORT':
                            pnl_pct = (entry - price) / entry
                            if not pos['breakeven'] and pnl_pct >= BREAKEVEN_TRIGGER:
                                pos['stop_price'] = entry * 0.9985
                                pos['breakeven'] = True
                                add_log(f"Безубыток SHORT {lbl} -> ${pos['stop_price']:,.2f}")
                                notify(f"🛡 *БЕЗУБЫТОК `{lbl}` (SHORT)*\nСтоп перенесён в плюс: `${pos['stop_price']:,.2f}`")

                            if price <= entry * (1 - TAKE_PROFIT_PCT) or price >= pos['stop_price']:
                                order = close_position(symbol, "SHORT", amt)
                                if order.get("code") == 0:
                                    profit = (entry - price) * amt
                                    pos.update({'in_position': False, 'side': None, 'entry_price': 0.0, 'breakeven': False})
                                    state['trades_count'] += 1
                                    state['total_profit_vst'] += profit
                                    tag = "💰 *ТЕЙК-ПРОФИТ*" if profit > 0 else "🛑 *СТОП-ЛОСС*"
                                    add_log(f"CLOSE SHORT {lbl} (${price:,.2f}): {profit:+.2f} VST")
                                    notify(f"{tag} SHORT `{lbl}`\nВыход: `${price:,.2f}` | Результат: `{profit:+.2f} VST`")
                except Exception as e:
                    print(symbol, e)
        time.sleep(60)

def main_keyboard():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row("▶️ Старт торговли", "⏸ Стоп торговли")
    kb.row("💼 Баланс и позиции", "🧠 Теханализ (EMA + RSI)")
    return kb
