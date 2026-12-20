from telebot import types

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
        f"📈 *Аналитика эффективности (Pro v2.1):*\n"
        f"• Всего сделок: `{total}` (✅ `{wins}` / ❌ `{losses}`)\n"
        f"• Winrate: `{wr:.1f}%` *(цель > 40%)*\n"
        f"• Общий итог: `{state['total_profit']:+.2f} {unit}`\n\n"
        f"*Вклад по монетам:*\n"
        f"• BTC: `{cs['BTC']:+.2f} {unit}`\n"
        f"• ETH: `{cs['ETH']:+.2f} {unit}`\n"
        f"• SOL: `{cs['SOL']:+.2f} {unit}`"
    )
