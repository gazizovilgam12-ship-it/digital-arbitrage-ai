@bot.message_handler(func=lambda m: m.text == "🧠 Теханализ (EMA + RSI + ATR)")
def cmd_ta(m):
    lines = []
    for s, c in COINS.items():
        try:
            price, ema, rsi, atr, trend = calc_indicators(s, mode=MODE)
            arrow = "↗️ Рост (LONG)" if trend == "UP" else "↘️ Падение (SHORT)"
            vol_st = "✅ Активен" if atr >= MIN_ATR_PCT else "💤 Спит (<0.22%)"
            lines.append(f"*{c['label']}* (`${price:,.2f}`)\n  EMA: `${ema:,.2f}` | RSI: `{rsi:.1f}`\n  ATR: `{atr:.2f}%` ({vol_st}) | {arrow}")
        except Exception as e:
            lines.append(f"*{c['label']}*: ошибка ({e})")
    bot.send_message(m.chat.id, "🧠 *Теханализ 15m свечей:*\n\n" + "\n\n".join(lines), parse_mode='Markdown')

@app.route('/')
def index():
    return f"Digital Arbitrage AI Pro v2.0 ({MODE}) is running 24/7!"

@app.route('/api/stats')
def api_stats():
    try:
        bal = get_bal()
    except Exception:
        bal = None
    r = jsonify({"is_running": state['is_running'], "balance_vst": bal, "trades_count": state['trades_count'], "total_profit_vst": round(state['total_profit'], 2), "positions": state['positions'], "logs": state['recent_logs']})
    r.headers.add("Access-Control-Allow-Origin", "*")
    return r

if __name__ == '__main__':
    threading.Thread(target=lambda: app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 10000))), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    bot.infinity_polling(skip_pending=True)
