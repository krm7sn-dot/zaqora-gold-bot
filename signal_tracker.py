import sqlite3, os, time, threading, urllib.request, json, re

DB_PATH = os.path.expanduser("~/trades_history.db")

TF_SECONDS = {
    "1m": 60, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "1H": 3600, "4h": 14400, "4H": 14400,
    "1D": 86400, "1W": 604800, "1M": 2592000
}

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

def _fetch_live_price(symbol: str) -> float:
    clean = symbol.replace("/", "").upper()
    yf_sym = "GC=F" if "XAU" in clean or "GOLD" in clean else f"{clean}=X"
    url = "https://yahoo.com" + f"{yf_sym}?interval=1m&range=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return float(data["chart"]["result"][0]["meta"]["regularMarketPrice"])
    except Exception:
        return 0.0

def _evaluate_after_expiry(row_id: int, symbol: str, direction: str, entry_price: float, wait_sec: int):
    time.sleep(wait_sec + 3)
    exit_price = _fetch_live_price(symbol)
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

def record_signal(bot: str, symbol: str, tf: str, direction: str, reason: str = ""):
    if direction not in ("CALL", "PUT"):
        return
    init_db()
    entry_price = _fetch_live_price(symbol)
    if entry_price <= 0:
        m = re.search(r"([0-9]{1,5}\.[0-9]{1,5})", reason)
        if m:
            entry_price = float(m.group(1))
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO signals (ts, bot, symbol, tf, direction, entry_price, result, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (int(time.time()), bot, symbol, tf, direction, entry_price, "PENDING", reason[:250])
    )
    row_id = cur.lastrowid
    conn.commit()
    conn.close()

    wait_sec = TF_SECONDS.get(tf, 300)
    t = threading.Thread(target=_evaluate_after_expiry, args=(row_id, symbol, direction, entry_price, wait_sec), daemon=True)
    t.start()
