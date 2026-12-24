import time
from telebot import types
from flask import jsonify
from strategy import calc_indicators

VERSION = "Pro v2.3"

_bal_cache = {"t": 0.0, "v": None}


def clean(t):
    """Убирает символы, ломающие Markdown в Telegram."""
    return str(t).replace("_", " ").replace("*", "").replace("`", "'")[:200]


def get_keyboard():
    m = types.ReplyKeyboardMarkup(resize_keyboard=True)
    m.row("▶️ Старт торговли", "⏸ Стоп торговли")
    m.row("💼 Баланс и позиции", "🧠 Теханализ (EMA + RSI + ATR)")
    m.row("📈 Аналитика и Winrate")
    return m


def format_analytics(state, unit):
    total = state['trades_count']
    wins = state['wins']
    be = state.get('be_count', 0)
    losses = state['losses']
    wr = (wins / total * 100) if total > 0 else 0.0
    coin_lines = "\n".join(
        f"• {lbl}: `{val:+.2f} {unit}`" for lbl, val in state['coin_stats'].items()
    )
    return (
        f"📈 *Аналитика эффективности ({VERSION}):*\n"
        f"• Всего сделок: `{total}`\n"
        f"• 💰 Тейки: `{wins}`\n"
        f"• 🛡 Безубытки: `{be}`\n"
        f"• 🛑 Стопы: `{losses}`\n"
        f"• Winrate (только тейки): `{wr:.1f}%` *(ориентир безубыточности ≈ 38%, приблизительно)*\n"
        f"• Общий итог: `{state['total_profit']:+.2f} {unit}`\n\n"
        f"*Вклад по монетам:*\n{coin_lines}\n\n"
        f"_Если база подключена, статистика сохраняется при перезапуске. "
        f"Прибыль оценочная, настоящие цифры смотри в истории BingX._"
    )


def format_ta(coins, mode, min_atr):
    lines = []
    for s, c in coins.items():
        try:
            price, ema, rsi, atr, trend = calc_indicators(s, mode=mode)
            if trend == "UP":
                arrow = "↗️ Рост (ищем LONG при RSI ≤ 42)"
            elif trend == "DOWN":
                arrow = "↘️ Падение (ищем SHORT при RSI ≥ 58)"
            else:
                arrow = "➡️ Флэт (входов нет)"
            vol_st = "✅ Активен" if atr >= min_atr else f"💤 Спит (<{min_atr}%)"
            lines.append(
                f"*{c['label']}* (`${price:,.2f}`)\n"
                f"  EMA: `${ema:,.2f}` | RSI: `{rsi:.1f}`\n"
                f"  ATR: `{atr:.2f}%` ({vol_st})\n"
                f"  {arrow}"
            )
        except Exception as e:
            lines.append(f"*{c['label']}*: ошибка ({clean(e)})")
    return "🧠 *Теханализ 15m свечей (закрытые):*\n\n" + "\n\n".join(lines)


def _cached_balance(get_bal_fn, ttl=30):
    now = time.time()
    if now - _bal_cache["t"] < ttl:
        return _bal_cache["v"]
    try:
        value = get_bal_fn()
    except Exception:
        value = _bal_cache["v"]  # при сбое показываем последнее известное
    _bal_cache["t"] = now
    _bal_cache["v"] = value
    return value


def make_stats_json(state, get_bal_fn):
    positions = {}
    for sym, p in state['positions'].items():
        positions[sym] = {
            "in_position": p.get("in_position", False),
            "side": p.get("side"),
            "entry_price": p.get("entry_price", 0.0),
            "stop": p.get("stop", 0.0),
            "be": p.get("be", False),
            "last_price": p.get("last_price", 0.0),
            "rsi": p.get("rsi", 50.0),
            "atr": p.get("atr", 0.0),
        }
    r = jsonify({
        "is_running": state['is_running'],
        "balance_vst": _cached_balance(get_bal_fn),
        "trades_count": state['trades_count'],
        "wins": state['wins'],
        "be_count": state.get('be_count', 0),
        "losses": state['losses'],
        "total_profit_vst": round(state['total_profit'], 2),
        "positions": positions,
        "logs": state['recent_logs'],
    })
    r.headers.add("Access-Control-Allow-Origin", "*")
    return r


# END ui.py
