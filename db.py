import os
import time
import queue
import threading
import datetime
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

try:
    import psycopg2
except Exception as e:
    psycopg2 = None
    print("DB: psycopg2 недоступен:", e)

CREATE_SQL = ("CREATE TABLE IF NOT EXISTS trades ("
              "id SERIAL PRIMARY KEY, "
              "ts TIMESTAMPTZ NOT NULL, "
              "label TEXT NOT NULL, "
              "pnl DOUBLE PRECISION NOT NULL)")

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
        q = [(k, v) for k, v in parse_qsl(p.query) if k != "channel_binding"]
        if not any(k == "sslmode" for k, _ in q):
            q.append(("sslmode", "require"))
        return urlunsplit((p.scheme, p.netloc, p.path, urlencode(q), p.fragment))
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
    finally:
        conn.close()
    _table_ok = True


def _write(item):
    if not _table_ok:
        _ensure_table()
    ts, label, pnl = item
    conn = _connect()
    try:
        with conn, conn.cursor() as cur:
            cur.execute("INSERT INTO trades (ts, label, pnl) VALUES (to_timestamp(%s), %s, %s)",
                        (ts, label, pnl))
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
                print("DB write:", type(e).__name__, str(e)[:150])
                time.sleep(5 * (attempt + 1))
        else:
            print("DB: сделка не записана:", item)


def init():
    """Подключается к базе и создаёт таблицу. True, если всё готово."""
    global _enabled, _url, _worker_started
    _url = _make_url()
    if not _url or psycopg2 is None:
        print("DB: выключена (нет DATABASE_URL или psycopg2)")
        return False
    _enabled = True
    if not _worker_started:
        _worker_started = True
        threading.Thread(target=_worker, daemon=True).start()
    for _ in range(3):
        try:
            _ensure_table()
            print("DB: подключена")
            return True
        except Exception as e:
            print("DB init:", type(e).__name__, str(e)[:150])
            time.sleep(3)
    return False


def save_trade(label, pnl):
    """Ставит сделку в очередь на запись. Не падает и не ждёт базу."""
    if not _enabled:
        return
    try:
        _q.put_nowait((time.time(), str(label), float(pnl)))
    except Exception as e:
        print("DB queue:", e)


def _day_start():
    """Начало торгового дня: последние 21:00 МСК (18:00 UTC), unix-время."""
    now = datetime.datetime.now(datetime.timezone.utc)
    b = now.replace(hour=18, minute=0, second=0, microsecond=0)
    if now < b:
        b -= datetime.timedelta(days=1)
    return b.timestamp()


def load_stats():
    """Статистика из базы для старта бота. None, если базы нет или она не ответила."""
    if not _enabled:
        return None
    try:
        conn = _connect()
        try:
            with conn, conn.cursor() as cur:
                cur.execute("SELECT label, COUNT(*), COALESCE(SUM(pnl), 0), "
                            "COUNT(*) FILTER (WHERE pnl > 0) FROM trades GROUP BY label")
                rows = cur.fetchall()
                cur.execute("SELECT COUNT(*), COALESCE(SUM(pnl), 0) FROM trades "
                            "WHERE ts >= to_timestamp(%s)", (_day_start(),))
                d = cur.fetchone()
        finally:
            conn.close()
        total = sum(r[1] for r in rows)
        wins = sum(r[3] for r in rows)
        return {'trades_count': int(total), 'wins': int(wins), 'losses': int(total - wins),
                'total_profit': float(sum(r[2] for r in rows)),
                'coin_stats': {r[0]: float(r[2]) for r in rows},
                'daily_trades': int(d[0]), 'daily_profit': float(d[1])}
    except Exception as e:
        print("DB load:", type(e).__name__, str(e)[:150])
        return None


# END db.py
