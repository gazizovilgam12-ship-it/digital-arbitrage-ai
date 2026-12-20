from telebot import types
from flask import jsonify
from strategy import calc_indicators

def get_keyboard():
    m = types.ReplyKeyboardMarkup(resize_keyboard=True)
    m.row("▶️ Старт торговли", "⏸ Стоп торговли")
    m.row("💼 Баланс и позиции", "🧠 Теханализ (EMA + RSI + ATR)")
    m.row("📈 Аналитика и Winrate")
    return m

def format_analytics(state, unit):
    total = state['trades_count']
    wins = state['wins']
    losses = state['losses']
    wr = (wins / total * 100) if total > 0 else 0.0
    cs = state['coin_stats']
    return (
        f"📈 *Аналитика эффективности (Pro v2.2):*\n"
        f"• Всего сделок: `{total}` (✅ `{wins}` / ❌ `{losses}`)\n"
        f"• Winrate: `{wr:.1f}%` *(цель > 40%)*\n"
        f"• Общий итог: `{state['total_profit']:+.2f} {unit}`\n\n"
        f"*Вклад по монетам:*\n"
        f"• BTC: `{cs['BTC']:+.2f} {unit}`\n"
        f"• ETH: `{cs['ETH']:+.2f} {unit}`\n"
        f"• SOL: `{cs['SOL']:+.2f} {unit}`"
    )

def format_ta(coins, mode, min_atr):
    lines = []
    for s, c in coins.items():
        try:
            price, ema, rsi, atr, trend = calc_indicators(s, mode=mode)
            arrow = "↗️ Рост (LONG)" if trend == "UP" else "↘️ Падение (SHORT)"
            vol_st = "✅ Активен" if atr >= min_atr else "💤 Спит (<0.22%)"
            lines.append(f"*{c['label']}* (`${price:,.2f}`)\n  EMA: `${ema:,.2f}` | RSI: `{rsi:.1f}`\n  ATR: `{atr:.2f}%` ({vol_st}) | {arrow}")
        except Exception as e:
            lines.append(f"*{c['label']}*: ошибка ({e})")
    return "🧠 *Теханализ 15m свечей:*\n\n" + "\n\n".join(lines)

def make_stats_json(state, get_bal_fn):
    try:
        bal = get_bal_fn()
    except Exception:
        bal = None
    r = jsonify({
        "is_running": state['is_running'],
        "balance_vst": bal,
        "trades_count": state['trades_count'],
        "total_profit_vst": round(state['total_profit'], 2),
        "positions": state['positions'],
        "logs": state['recent_logs']
    })
    r.headers.add("Access-Control-Allow-Origin", "*")
    return r
