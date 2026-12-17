import re
import sqlite3, os, time, threading, urllib.request, urllib.parse, json, logging

logging.basicConfig(level=logging.INFO, format="%(asctime)s [TRACKER] %(message)s")
DB_PATH = os.path.expanduser("~/trades_history.db")

TF_SECONDS = {
    "1m": 60, "1min": 60, "5m": 300, "5min": 300, "15m": 900, "15min": 900,
    "30m": 1800, "30min": 1800, "1h": 3600, "1H": 3600, "4h": 14400, "4H": 14400,
    "1D": 86400, "1d": 86400, "1W": 604800, "1w": 604800, "1M": 2592000
}

def _td_key() -> str:
    key = os.environ.get("TD_API_KEY") or os.environ.get("TWELVE_DATA_API_KEY", "")
    if not key:
        for env_p in ["~/gold_bot/.gold_env", "~/qawi_bot/.bot_env"]:
            ep = os.path.expanduser(env_p)
            if os.path.exists(ep):
                m = re.search(r"(?:TD_API_KEY|TWELVE_DATA_API_KEY)\s*=\s*['\"]?([A-Za-z0-9]+)", open(ep, encoding="utf-8").read())
                if m:
                    return m.group(1)
    return key

def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts INTEGER,
            bot TEXT,
            symbol TEXT,
            tf TEXT,
            direction TEXT,
            entry_price REAL,
            exit_price REAL,
            result TEXT,
            reason TEXT
        )
    """)
    conn.commit()
    conn.close()

def _fetch_td_live_price(symbol: str) -> float:
    key = _td_key()
    if not key:
        logging.warning("TD_API_KEY missing in tracker")
        return 0.0
    sym = symbol.upper().strip()
    if sym == "XAUUSD":
        sym = "XAU/USD"
    q = urllib.parse.quote(sym)
    url = "https://api.twelvedata." + f"com/price?symbol={q}&apikey={key}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if "price" in data:
                return float(data["price"])
    except Exception as e:
        logging.warning(f"TD price fetch failed for {symbol}: {e}")
    return 0.0

def _evaluate_after_expiry(row_id: int, symbol: str, direction: str, entry_price: float, wait_sec: int):
    if wait_sec > 0:
        time.sleep(wait_sec + 2)
    exit_price = _fetch_td_live_price(symbol)
    if exit_price <= 0 or entry_price <= 0:
        res = "NO_DATA"
    elif (direction == "CALL" and exit_price > entry_price) or (direction == "PUT" and exit_price < entry_price):
        res = "WIN"
    elif exit_price == entry_price:
        res = "TIE"
    else:
        res = "LOSS"

    conn = sqlite3.connect(DB_PATH)
    conn.execute("UPDATE signals SET exit_price = ?, result = ? WHERE id = ?", (exit_price, res, row_id))
    conn.commit()
    conn.close()
    logging.info(f"Signal #{row_id} ({symbol} {direction}) -> {res} (Entry: {entry_price}, Exit: {exit_price})")

def resume_pending_signals():
    init_db()
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("SELECT id, ts, symbol, tf, direction, entry_price FROM signals WHERE result = 'PENDING'").fetchall()
    conn.close()
    now = int(time.time())
    for row_id, ts, symbol, tf, direction, entry_price in rows:
        dur = TF_SECONDS.get(tf, 300)
        rem = (ts + dur) - now
        threading.Thread(target=_evaluate_after_expiry, args=(row_id, symbol, direction, entry_price, max(rem, 0)), daemon=True).start()

def record_signal(bot: str, symbol: str, tf: str, direction: str, reason: str = ""):
    tf = tf if tf == "1M" else tf.lower()
    if direction not in ("CALL", "PUT"):
        return
    init_db()
    now = int(time.time())
    dur = TF_SECONDS.get(tf, 300)

    conn = sqlite3.connect(DB_PATH)
    dup = conn.execute(
        "SELECT id FROM signals WHERE symbol = ? AND tf = ? AND direction = ? AND ts > ?",
        (symbol, tf, direction, now - int(dur * 0.85))
    ).fetchone()
    if dup:
        conn.close()
        return

    entry_price = _fetch_td_live_price(symbol)
    if entry_price <= 0:
        conn.close()
        logging.warning(f"Skipping signal record for {symbol} ({tf}) because entry_price=0")
        return

    cur = conn.cursor()
    cur.execute(
        "INSERT INTO signals (ts, bot, symbol, tf, direction, entry_price, result, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (now, bot, symbol, tf, direction, entry_price, "PENDING", reason[:250])
    )
    row_id = cur.lastrowid
    conn.commit()
    conn.close()

    threading.Thread(target=_evaluate_after_expiry, args=(row_id, symbol, direction, entry_price, dur), daemon=True).start()

resume_pending_signals()
