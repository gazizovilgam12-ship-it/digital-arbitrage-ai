import os
import time
import threading
import hmac
import telebot
from flask import Flask, request, jsonify
from strategy import (bingx_req, run_exchange_test,
                      calc_indicators)
from ui import (get_keyboard, format_analytics,
                format_ta, make_stats_json, clean)
from engine import sync_positions, run_engine
from positions import levels
import db

VERSION = "Pro v2.3"
TEST_PCT = 0.002    # тестовая сделка: 0.2% (только DEMO)
RUN_KEY = "_running"    # запись «Старт/Стоп» в базе

BOT_TOKEN = os.environ.get("BOT_TOKEN")
KEY = (os.environ.get("BINGX_API_KEY") or "").strip()
SEC = (os.environ.get("BINGX_SECRET_KEY") or "").strip()
ADMIN = (os.environ.get("ADMIN_CHAT_ID") or "").strip()
MODE = (os.environ.get("TRADING_MODE")
        or "DEMO").strip().upper()
PANEL_TOKEN = (os.environ.get("PANEL_TOKEN") or "").strip()
UNIT = "USDT" if MODE == "REAL" else "VST"

ADMIN_ID = int(ADMIN) if ADMIN.isdigit() else None
if ADMIN_ID is None:
    print("ВНИМАНИЕ: ADMIN_CHAT_ID не задан, "
          "бот никому не отвечает!")

_as = (os.environ.get("AUTOSTART") or "").strip().lower()
if _as in ("1", "true", "yes"):
    AUTOSTART = True
elif _as in ("0", "false", "no"):
    AUTOSTART = False
else:
    AUTOSTART = (MODE != "REAL")

bot = telebot.TeleBot(BOT_TOKEN)
app = Flask(__name__)

COINS = {
    "BTC-USDT": {"amount": 0.002, "label": "BTC"},
    "ETH-USDT": {"amount": 0.05,  "label": "ETH"},
    "SOL-USDT": {"amount": 1.0,   "label": "SOL"},
}
CFG = {'sl': 0.008, 'tp': 0.016, 'be': 0.007, 'atr': 0.22}

state = {
    'chat_id': ADMIN_ID,
    'is_running': False,    # решает restore_running
    'trades_count': 0, 'wins': 0, 'losses': 0,
    'total_profit': 0.0, 'daily_trades': 0,
    'daily_profit': 0.0, 'last_report_date': "",
    'coin_stats': {c['label']: 0.0
                   for c in COINS.values()},
    'recent_logs': [],
    'positions': {
        s: {'in_position': False, 'side': None,
            'entry_price': 0.0, 'stop': 0.0,
            'be': False, 'last_price': 0.0,
            'rsi': 50.0, 'atr': 0.0}
        for s in COINS}
}

_warned_users = set()
_test_lock = threading.Lock()


def log(msg):
    stamp = time.strftime('%H:%M:%S')
    state['recent_logs'].insert(0, f"[{stamp}] {msg}")
    state['recent_logs'] = state['recent_logs'][:20]


def get_bal_info():
    """Возвращает (эквити, доступная маржа)."""
    d = bingx_req(KEY, SEC, "GET",
                  "/openApi/swap/v2/user/balance",
                  signed=True, mode=MODE)
    if d.get("code") == 0:
        b = d.get("data", {})
        if isinstance(b, dict) and "balance" in b:
            b = b["balance"]
        elif isinstance(b, list) and b:
            b = b[0]
        if isinstance(b, dict):
            avail = float(
                b.get('availableMargin', 0) or 0)
            equity = float(b.get('equity')
                           or b.get('balance') or avail)
            return equity, avail
    raise Exception(d.get("msg", str(d)))


def get_bal():
    return get_bal_info()[0]


def order(symbol, side, direction, qty):
    p = {"symbol": symbol, "side": side,
         "positionSide": direction, "type": "MARKET",
         "quantity": qty}
    url = "/openApi/swap/v2/trade/order"
    r = bingx_req(KEY, SEC, "POST", url, p,
                  signed=True, mode=MODE)
    if r.get("code") == 109400:
        p["positionSide"] = "BOTH"
        r = bingx_req(KEY, SEC, "POST", url, p,
                      signed=True, mode=MODE)
    return r


def send(txt):
    if not state['chat_id']:
        return
    try:
        bot.send_message(state['chat_id'], txt,
                         parse_mode='Markdown')
    except Exception as e:
        print("send:", e)
        try:
            plain = txt.replace("*", "")
            plain = plain.replace("`", "")
            plain = plain.replace("_", " ")
            bot.send_message(state['chat_id'], plain)
        except Exception as e2:
            print("send plain:", e2)


def load_saved_stats():
    """Подключает базу и подтягивает статистику.
    Возвращает текст для Telegram."""
    try:
        if not os.environ.get("DATABASE_URL"):
            return ("🗄 База не настроена: "
                    "статистика только в памяти.")
        db.init()
        s = db.load_stats()
        if s is None:
            return ("⚠️ База не ответила: статистика "
                    "пока только в памяти, новые сделки "
                    "будут дозаписаны при появлении связи.")
        coins_saved = s.pop('coin_stats')
        state.update(s)
        for k, v in coins_saved.items():
            state['coin_stats'][k] = v
        return (f"🗄 База подключена. Загружено сделок: "
                f"`{s['trades_count']}`")
    except Exception as e:
        print("load_saved_stats:", e)
        return ("⚠️ Ошибка подключения базы: "
                "статистика только в памяти.")


def save_running(on):
    """Запоминает выбор «Старт/Стоп».
    Лежит в таблице позиций под особым ключом."""
    try:
        db.save_position(RUN_KEY, {"on": bool(on)})
    except Exception as e:
        print("save_running:", e)


def restore_running():
    """Решает после запуска, включать ли торговлю.
    Возвращает предупреждение или пустую строку."""
    if ADMIN_ID is None or MODE == "REAL":
        return ""       # REAL включается только вручную
    if not AUTOSTART:
        return ""
    if not os.environ.get("DATABASE_URL"):
        state['is_running'] = True
        return ""
    saved = db.load_positions()
    if saved is None:
        return ("\n⚠️ Не знаю, была ли включена торговля: "
                "стою на паузе.")
    record = saved.get(RUN_KEY)
    if record is None:
        state['is_running'] = True
    else:
        state['is_running'] = bool(record.get("on"))
    return ""


def admin_only(m):
    return ADMIN_ID is not None and m.chat.id == ADMIN_ID


@bot.message_handler(commands=['start'], func=admin_only)
def cmd_start(m):
    warn = ""
    if MODE == "REAL":
        warn = "\n⚠️ *РЕАЛЬНЫЙ СЧЁТ!*"
    st = ("включена" if state['is_running']
          else "на паузе (нажми ▶️ Старт торговли)")
    bot.send_message(
        m.chat.id,
        f"🧠 *Digital Arbitrage AI — {VERSION} "
        f"({MODE})*{warn}\nТорговля: {st}",
        parse_mode='Markdown',
        reply_markup=get_keyboard())


@bot.message_handler(
    func=lambda m: admin_only(m)
    and m.text == "▶️ Старт торговли")
def cmd_run(m):
    state['is_running'] = True
    save_running(True)
    bot.send_message(
        m.chat.id,
        "✅ *Торговля ЗАПУЩЕНА.* Бот ищет новые входы.",
        parse_mode='Markdown')


@bot.message_handler(
    func=lambda m: admin_only(m)
    and m.text == "⏸ Стоп торговли")
def cmd_stop(m):
    state['is_running'] = False
    save_running(False)
    bot.send_message(
        m.chat.id,
        "⏸ *Новые входы остановлены.*\n"
        "Открытые позиции продолжают сопровождаться: "
        "стоп, тейк и безубыток работают.",
        parse_mode='Markdown')


@bot.message_handler(
    func=lambda m: admin_only(m)
    and m.text == "💼 Баланс и позиции")
def cmd_bal(m):
    sync_positions(state, COINS, KEY, SEC, MODE, CFG['sl'])
    try:
        eq, av = get_bal_info()
        bal = (f"• Эквити: `{eq:,.2f}` {UNIT}\n"
               f"• Доступно: `{av:,.2f}` {UNIT}")
    except Exception as e:
        bal = f"• Баланс: ошибка ({clean(e)})"
    st = ("🟢 Входы включены" if state['is_running']
          else "⏸ Входы на паузе")
    lines = []
    for s, c in COINS.items():
        p = state['positions'][s]
        if p['in_position']:
            be = " 🛡" if p['be'] else ""
            lines.append(
                f"• {c['label']}: *{p['side']}* по "
                f"`${p['entry_price']:,.2f}` | стоп "
                f"`${p['stop']:,.2f}`{be}")
        else:
            lines.append(
                f"• {c['label']}: ⚪ Ждёт (RSI "
                f"`{p['rsi']}`, ATR `{p['atr']}%`)")
    bot.send_message(
        m.chat.id,
        f"💼 *Счёт BingX ({MODE}):* {st}\n{bal}\n"
        f"• Сделок: `{state['trades_count']}` | "
        f"Прибыль (оценка): "
        f"`{state['total_profit']:+.2f} {UNIT}`\n\n"
        + "\n".join(lines),
        parse_mode='Markdown')


@bot.message_handler(
    func=lambda m: admin_only(m)
    and m.text == "🧠 Теханализ (EMA + RSI + ATR)")
def cmd_ta(m):
    bot.send_message(
        m.chat.id,
        format_ta(COINS, MODE, CFG['atr']),
        parse_mode='Markdown')


@bot.message_handler(
    func=lambda m: admin_only(m)
    and m.text == "📈 Аналитика и Winrate")
def cmd_stats(m):
    bot.send_message(m.chat.id,
                     format_analytics(state, UNIT),
                     parse_mode='Markdown')


@bot.message_handler(commands=['test_order'],
                     func=admin_only)
def cmd_test_order(m):
    """Тест стоп/тейк на бирже. Только DEMO,
    только при выключенной торговле."""
    sym = "SOL-USDT"
    if MODE == "REAL":
        bot.send_message(
            m.chat.id, "⛔ Тест разрешён только на DEMO.")
        return
    if state['is_running']:
        bot.send_message(
            m.chat.id,
            "⏸ Сначала нажми «Стоп торговли», "
            "потом повтори /test_order.")
        return
    try:
        sync_positions(state, COINS, KEY, SEC,
                       MODE, CFG['sl'])
    except Exception as e:
        bot.send_message(
            m.chat.id,
            f"⚠️ Не удалось проверить позиции: {clean(e)}")
        return
    if state['positions'][sym]['in_position']:
        bot.send_message(
            m.chat.id,
            "⛔ По SOL уже есть открытая позиция. "
            "Тест отменён.")
        return
    if not _test_lock.acquire(blocking=False):
        bot.send_message(
            m.chat.id,
            "⏳ Тест уже выполняется, подожди ответа.")
        return
    bot.send_message(
        m.chat.id,
        "🧪 Тест запущен (SOL, DEMO). "
        "Ответ придёт через 10-20 секунд...")

    def work():
        try:
            lines = run_exchange_test(
                KEY, SEC, sym,
                COINS[sym]['amount'], MODE)
            bot.send_message(
                m.chat.id,
                "🧪 Результат теста:\n" + "\n".join(lines))
        except Exception as e:
            try:
                bot.send_message(
                    m.chat.id,
                    f"⚠️ Тест упал: {type(e).__name__}: "
                    f"{str(e)[:200]}\n"
                    f"Проверь позицию по SOL вручную!")
            except Exception:
                pass
        finally:
            _test_lock.release()

    threading.Thread(target=work, daemon=True).start()


@bot.message_handler(commands=['test_trade'],
                     func=admin_only)
def cmd_test_trade(m):
    """Тестовая сделка BTC LONG с близкими стопом
    и тейком. Только DEMO."""
    sym = "BTC-USDT"
    if MODE != "DEMO":
        bot.send_message(
            m.chat.id, "⛔ Тест разрешён только на DEMO.")
        return
    if state['is_running']:
        bot.send_message(
            m.chat.id,
            "⏸ Сначала нажми «Стоп торговли», "
            "потом повтори /test_trade.")
        return
    if not _test_lock.acquire(blocking=False):
        bot.send_message(
            m.chat.id,
            "⏳ Тест уже выполняется, подожди ответа.")
        return
    try:
        sync_positions(state, COINS, KEY, SEC,
                       MODE, CFG['sl'])
        if not state.get('sync_ok'):
            bot.send_message(
                m.chat.id,
                "⚠️ Биржа не ответила. Тест отменён.")
            return
        if any(p['in_position']
               for p in state['positions'].values()):
            bot.send_message(
                m.chat.id,
                "⛔ Уже есть открытая позиция. "
                "Тест отменён.")
            return
        price = calc_indicators(sym, mode=MODE)[0]
        qty = COINS[sym]['amount']
        stop, take = levels("LONG", price,
                            TEST_PCT, TEST_PCT)
        pos = state['positions'][sym]
        # позиция записывается до ордера
        pos.update({
            'in_position': True, 'side': "LONG",
            'entry_price': price, 'stop': stop,
            'take': take, 'be': False,
            'opened_ts': time.time(), 'prot': False,
            'prot_fail': 0, 'amt': qty})
        r = order(sym, "BUY", "LONG", qty)
        if r.get("code") != 0:
            pos.update({'in_position': False,
                        'side': None,
                        'entry_price': 0.0, 'amt': 0.0})
            bot.send_message(
                m.chat.id,
                f"⚠️ Ордер не прошёл: "
                f"{clean(r.get('msg', r))}\n"
                f"Проверь «Баланс и позиции».")
            return
        log(f"TEST LONG BTC по ${price:,.2f}")
        bot.send_message(
            m.chat.id,
            f"🧪 ТЕСТОВЫЙ ВХОД LONG BTC (DEMO)\n"
            f"Вход: ${price:,.2f} | объём {qty}\n"
            f"Тейк: ${take:,.2f} | Стоп: ${stop:,.2f}\n"
            f"Стоп и тейк на бирже появятся "
            f"в течение минуты.")
    except Exception as e:
        bot.send_message(
            m.chat.id,
            f"⚠️ Тест упал: {type(e).__name__}. "
            f"Проверь позицию по BTC вручную!")
        print("test_trade:", e)
    finally:
        _test_lock.release()


@bot.message_handler(commands=['income'], func=admin_only)
def cmd_income(m):
    """История доходов BingX по BTC за 7 дней."""
    sym = "BTC-USDT"
    start = int((time.time() - 7 * 86400) * 1000)
    try:
        r = bingx_req(
            KEY, SEC, "GET",
            "/openApi/swap/v2/user/income",
            {"symbol": sym, "startTime": start,
             "limit": 100},
            signed=True, mode=MODE)
        data = r.get("data") or []
        if not isinstance(data, list):
            bot.send_message(m.chat.id, str(r)[:1500])
            return
        lines = [
            f"income {sym}: code={r.get('code')} "
            f"msg={str(r.get('msg'))[:100]}",
            f"записей: {len(data)}"]
        for i in data[:30]:
            sec_msk = (int(i.get('time', 0)) / 1000
                       + 3 * 3600)
            t = time.strftime('%d.%m %H:%M:%S',
                              time.gmtime(sec_msk))
            lines.append(
                f"{t} | {i.get('symbol')} | "
                f"{i.get('incomeType')} | "
                f"{i.get('income')}")
        bot.send_message(m.chat.id, "\n".join(lines))
    except Exception as e:
        bot.send_message(
            m.chat.id, f"⚠️ income: {type(e).__name__}")


@bot.message_handler(func=lambda m: True)
def cmd_other(m):
    if admin_only(m):
        return
    uid = m.chat.id
    print("Чужой доступ:", uid)
    try:
        bot.send_message(uid, "⛔ Доступ закрыт.")
    except Exception:
        pass
    if uid not in _warned_users:
        _warned_users.add(uid)
        send(f"🚨 Кто-то пытался написать боту. "
             f"ID: `{uid}`. Доступ ему закрыт.")


@app.route('/')
def index():
    return (f"Digital Arbitrage AI {VERSION} ({MODE}) "
            f"is running 24/7!")


@app.route('/api/stats')
def api_stats():
    if PANEL_TOKEN:
        given = request.args.get("key", "")
        if not hmac.compare_digest(given.encode(),
                                   PANEL_TOKEN.encode()):
            r = jsonify({"error": "unauthorized"})
            r.status_code = 401
            r.headers.add(
                "Access-Control-Allow-Origin", "*")
            return r
    return make_stats_json(state, get_bal)


def run_web():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)


threading.Thread(target=run_web, daemon=True).start()
_db_note = load_saved_stats()
_run_note = restore_running()
threading.Thread(
    target=run_engine,
    args=(state, COINS, KEY, SEC, MODE, UNIT, CFG,
          order, send, get_bal, log),
    daemon=True).start()
send(_db_note + _run_note)
bot.infinity_polling(skip_pending=True)


# END bot.py
