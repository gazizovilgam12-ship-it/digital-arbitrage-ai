import os
import json
import time
import queue
import threading
import datetime
from urllib.parse import (urlsplit, urlunsplit,
                          parse_qsl, urlencode)

try:
    import psycopg2
except Exception as e:
    psycopg2 = None
    print("DB: psycopg2 недоступен:", e)

CREATE_SQL = (
    "CREATE TABLE IF NOT EXISTS trades ("
    "id SERIAL PRIMARY KEY, "
    "ts TIMESTAMPTZ NOT NULL, "
    "label TEXT NOT NULL, "
    "pnl DOUBLE PRECISION NOT NULL)")
ALTER_SQL = (
    "ALTER TABLE trades "
    "ADD COLUMN IF NOT EXISTS kind TEXT")
UID_SQL = (
    "ALTER TABLE trades "
    "ADD COLUMN IF NOT EXISTS uid TEXT")
PENDING_SQL = (
    "CREATE TABLE IF NOT EXISTS pending ("
    "uid TEXT PRIMARY KEY, "
    "data TEXT NOT NULL)")
OPEN_SQL = (
    "CREATE TABLE IF NOT EXISTS open_positions ("
    "sym TEXT PRIMARY KEY, "
    "data TEXT NOT NULL)")

_q = queue.Queue(maxsize=1000)
_enabled = False
_table_ok = False
_url = ""
_worker_started = False


def _make_url():
    u = (os.environ.get("DATABASE_URL") or "").strip()
    if not u:
        return ""
    try:
        p = urlsplit(u)
        q = [(k, v) for k, v in parse_qsl(p.query)
             if k != "channel_binding"]
        if not any(k == "sslmode" for k, _ in q):
            q.append(("sslmode", "require"))
        return urlunsplit((p.scheme, p.netloc, p.path,
                           urlencode(q), p.fragment))
    except Exception:
        return u


def _connect():
    return psycopg2.connect(_url, connect_timeout=10)


def _ensure_table():
    global _table_ok
    conn = _connect()
    try:
        with conn, conn.cursor() as cur:
            cur.execute(CREATE_SQL)
            cur.execute(ALTER_SQL)
            cur.execute(UID_SQL)
            cur.execute(PENDING_SQL)
            cur.execute(OPEN_SQL)
    finally:
        conn.close()
    _table_ok = True


def _write(item):
    if not _table_ok:
        _ensure_table()
    action = item[0]
    conn = _connect()
    try:
        with conn, conn.cursor() as cur:
            if action == "trade":
                _, ts, label, pnl, kind, uid, data = item
                cur.execute(
                    "INSERT INTO trades "
                    "(ts, label, pnl, kind, uid) "
                    "VALUES (to_timestamp(%s), "
                    "%s, %s, %s, %s)",
                    (ts, label, pnl, kind, uid))
                if uid and data:
                    cur.execute(
                        "INSERT INTO pending (uid, data) "
                        "VALUES (%s, %s) "
                        "ON CONFLICT (uid) DO NOTHING",
                        (uid, data))
            elif action == "fix":
                _, uid, pnl, kind = item
                cur.execute(
                    "UPDATE trades SET pnl = %s, "
                    "kind = COALESCE(%s, kind) "
                    "WHERE uid = %s", (pnl, kind, uid))
                cur.execute(
                    "DELETE FROM pending WHERE uid = %s",
                    (uid,))
            elif action == "drop":
                cur.execute(
                    "DELETE FROM pending WHERE uid = %s",
                    (item[1],))
            elif action == "pos":
                _, sym, data = item
                cur.execute(
                    "INSERT INTO open_positions "
                    "(sym, data) VALUES (%s, %s) "
                    "ON CONFLICT (sym) DO UPDATE "
                    "SET data = EXCLUDED.data",
                    (sym, data))
            elif action == "posdel":
                cur.execute(
                    "DELETE FROM open_positions "
                    "WHERE sym = %s", (item[1],))
    finally:
        conn.close()


def _worker():
    while True:
        item = _q.get()
        for attempt in range(5):
            try:
                _write(item)
                break
            except Exception as e:
                print("DB write:", type(e).__name__,
                      str(e)[:150])
                time.sleep(5 * (attempt + 1))
        else:
            print("DB: не записано:", item)


def init():
    """Подключается к базе и создаёт таблицы."""
    global _enabled, _url, _worker_started
    _url = _make_url()
    if not _url or psycopg2 is None:
        print("DB: выключена "
              "(нет DATABASE_URL или psycopg2)")
        return False
    _enabled = True
    if not _worker_started:
        _worker_started = True
        threading.Thread(target=_worker,
                         daemon=True).start()
    for _ in range(3):
        try:
            _ensure_table()
            print("DB: подключена")
            return True
        except Exception as e:
            print("DB init:", type(e).__name__,
                  str(e)[:150])
            time.sleep(3)
    return False


def _put(item):
    if not _enabled:
        return
    try:
        _q.put_nowait(item)
    except Exception as e:
        print("DB queue:", e)


def save_trade(label, pnl, kind="",
               uid=None, pending=None):
    """Ставит сделку в очередь на запись.
    uid и pending нужны, если pnl пока оценка."""
    try:
        data = json.dumps(pending) if pending else None
        item = ("trade", time.time(), str(label),
                float(pnl), str(kind), uid, data)
    except Exception as e:
        print("DB save:", e)
        return
    _put(item)


def resolve_trade(uid, pnl, kind=None):
    """Заменяет оценку на точный PnL и тип.
    kind=None: тип не менять."""
    try:
        item = ("fix", str(uid), float(pnl), kind)
    except Exception as e:
        print("DB resolve:", e)
        return
    _put(item)


def drop_pending(uid):
    """Перестаёт ждать: остаётся оценка."""
    _put(("drop", str(uid)))


def save_position(sym, data):
    """Запоминает открытую позицию."""
    try:
        item = ("pos", str(sym), json.dumps(data))
    except Exception as e:
        print("DB pos:", e)
        return
    _put(item)


def delete_position(sym):
    """Забывает позицию после закрытия."""
    _put(("posdel", str(sym)))


def _load_json(sql):
    """{ключ: данные} или None, если база не ответила."""
    if not _enabled:
        return None
    try:
        conn = _connect()
        try:
            with conn, conn.cursor() as cur:
                cur.execute(sql)
                rows = cur.fetchall()
        finally:
            conn.close()
        return {k: json.loads(v) for k, v in rows}
    except Exception as e:
        print("DB read:", type(e).__name__,
              str(e)[:150])
        return None


def load_pending():
    """Ожидающие уточнения сделки."""
    return _load_json("SELECT uid, data FROM pending")


def load_positions():
    """Сохранённые открытые позиции."""
    return _load_json(
        "SELECT sym, data FROM open_positions")


def _day_start():
    """Начало торгового дня: 21:00 МСК (18:00 UTC)."""
    now = datetime.datetime.now(datetime.timezone.utc)
    b = now.replace(hour=18, minute=0,
                    second=0, microsecond=0)
    if now < b:
        b -= datetime.timedelta(days=1)
    return b.timestamp()


def load_stats():
    """Статистика для лимитов риска.
    None, если базы нет или она не ответила."""
    if not _enabled:
        return None
    try:
        conn = _connect()
        try:
            with conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT label, COUNT(*), "
                    "COALESCE(SUM(pnl), 0), "
                    "COUNT(*) FILTER "
                    "(WHERE kind = 'tp'), "
                    "COUNT(*) FILTER "
                    "(WHERE kind = 'be') "
                    "FROM trades GROUP BY label")
                rows = cur.fetchall()
                cur.execute(
                    "SELECT COUNT(*), "
                    "COALESCE(SUM(pnl), 0) "
                    "FROM trades "
                    "WHERE ts >= to_timestamp(%s)",
                    (_day_start(),))
                d = cur.fetchone()
                cur.execute(
                    "SELECT pnl, "
                    "EXTRACT(EPOCH FROM ts) "
                    "FROM trades "
                    "ORDER BY ts DESC, id DESC "
                    "LIMIT 20")
                last = cur.fetchall()
                cur.execute(
                    "SELECT COALESCE(MAX(c), 0) FROM "
                    "(SELECT SUM(pnl) OVER "
                    "(ORDER BY ts, id) AS c "
                    "FROM trades) t")
                peak = cur.fetchone()[0]
        finally:
            conn.close()
        total = sum(r[1] for r in rows)
        wins = sum(r[3] for r in rows)
        be = sum(r[4] for r in rows)
        streak = 0
        for p, _ in last:
            if p < 0:
                streak += 1
            else:
                break
        last_ts = float(last[0][1]) if last else 0.0
        return {
            'trades_count': int(total),
            'wins': int(wins),
            'be_count': int(be),
            'losses': int(total - wins - be),
            'total_profit': float(sum(r[2] for r in rows)),
            'coin_stats': {r[0]: float(r[2])
                           for r in rows},
            'daily_trades': int(d[0]),
            'daily_profit': float(d[1]),
            'loss_streak': streak,
            'last_trade_ts': last_ts,
            'peak_profit': max(0.0, float(peak))}
    except Exception as e:
        print("DB load:", type(e).__name__,
              str(e)[:150])
        return None


# END db.py
