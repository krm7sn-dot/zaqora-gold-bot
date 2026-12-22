import calendar
import concurrent.futures
import heapq
import datetime as dt
import json
import logging
import os
import sqlite3
from contextlib import contextmanager
import threading
import uuid
import time
import urllib.parse
import urllib.request
from pathlib import Path
from gold_bot.config import current_engine_environment, engine_env_get
from gold_bot.safety import SafetyGate
from gold_bot.provider import request_json
from gold_bot.outbox import enqueue_in_transaction, init_outbox

_PROJECT_DIR = Path(__file__).resolve().parent


_ENGINE_ENV = current_engine_environment("gold")
_DEFAULT_DB = _PROJECT_DIR / "data" / "signals.sqlite3"
_DB_ENV = "GOLD_SIGNAL_DB_PATH"
# Never fall back to the process-wide SIGNAL_DB_PATH: it is shared by
# both standalone engines and can silently mix Gold/Forex signal history.
_configured_db = engine_env_get(_DB_ENV, "", _ENGINE_ENV)
DB_PATH = Path(_configured_db or str(_DEFAULT_DB)).expanduser().resolve()

# Keep these aliases compatible with the timeframe names used by both bots.
TF_INTERVALS = {
    "1m": "1min", "1min": "1min",
    "5m": "5min", "5min": "5min",
    "15m": "15min", "15min": "15min",
    "30m": "30min", "30min": "30min",
    "1h": "1h", "1H": "1h",
    "4h": "4h", "4H": "4h",
    "1d": "1day", "1D": "1day",
    "1w": "1week", "1W": "1week",
    "1M": "1month",
}
TF_SECONDS = {
    "1m": 60, "1min": 60, "5m": 300, "5min": 300,
    "15m": 900, "15min": 900, "30m": 1800, "30min": 1800,
    "1h": 3600, "1H": 3600, "4h": 14400, "4H": 14400,
    "1D": 86400, "1d": 86400, "1W": 604800, "1w": 604800,
    "1M": 2592000,
}


def _connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    if os.name == "posix":
        # Signal history and delivery payloads may contain private chat IDs.
        os.chmod(DB_PATH, 0o600)
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


@contextmanager
def _connection():
    """Commit or roll back each unit of work, then always close SQLite."""
    conn = _connect()
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def fetch_stats_snapshot():
    """Read the stats summary and latest signals, always releasing SQLite."""
    init_db()
    with _connection() as conn:
        grouped = conn.execute(
            "SELECT bot, tf, result, COUNT(*) FROM signals GROUP BY 1, 2, 3 ORDER BY 1, 2"
        ).fetchall()
        last5 = conn.execute(
            "SELECT bot, symbol, tf, direction, entry_price, exit_price, result FROM signals ORDER BY id DESC LIMIT 5"
        ).fetchall()
    return grouped, last5


def _td_key() -> str:
    return engine_env_get("TD_API_KEY", "", _ENGINE_ENV) or engine_env_get("TWELVE_DATA_API_KEY", "", _ENGINE_ENV)


def _expiry_timestamp(signal_ts: int, tf: str) -> int:
    """Return the signal expiry; monthly expiry uses a calendar month, not 30 days."""
    if tf == "1M":
        start = dt.datetime.fromtimestamp(signal_ts, tz=dt.timezone.utc)
        month = start.month % 12 + 1
        year = start.year + (1 if start.month == 12 else 0)
        day = min(start.day, calendar.monthrange(year, month)[1])
        return int(start.replace(year=year, month=month, day=day).timestamp())
    return signal_ts + TF_SECONDS.get(tf, 300)


def _interval_end(start: dt.datetime, tf: str) -> dt.datetime:
    if tf == "1M":
        month = start.month % 12 + 1
        year = start.year + (1 if start.month == 12 else 0)
        day = min(start.day, calendar.monthrange(year, month)[1])
        return start.replace(year=year, month=month, day=day)
    return start + dt.timedelta(seconds=TF_SECONDS.get(tf, 300))


def _select_expiry_candle(values: list[dict], expiry_ts: int, now_ts: int, tf: str) -> float:
    """Use the latest completed 1-minute close at/before expiry, never future data."""
    expiry = dt.datetime.fromtimestamp(expiry_ts, tz=dt.timezone.utc)
    now = dt.datetime.fromtimestamp(now_ts, tz=dt.timezone.utc)
    candidates = []
    for candle in values:
        try:
            raw = str(candle["datetime"]).replace("Z", "+00:00")
            start = dt.datetime.fromisoformat(raw)
            if start.tzinfo is None:
                start = start.replace(tzinfo=dt.timezone.utc)
            else:
                start = start.astimezone(dt.timezone.utc)
            end = _interval_end(start, "1m")
            # Never use a bar that closes after the requested expiry. Reject stale
            # data (weekends, market closures, or API gaps) rather than inventing
            # an outcome from an old price.
            age_seconds = (expiry - end).total_seconds()
            if end <= expiry and end <= now and 0 <= age_seconds <= 120:
                close = float(candle["close"])
                if close > 0:
                    candidates.append((end, close))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    if not candidates:
        return 0.0
    return max(candidates, key=lambda item: item[0])[1]


def _fetch_td_live_price(symbol: str) -> float:
    """Fetch a tick price for the entry only; exit evaluation uses completed candles."""
    SafetyGate.require_market_data()
    key = _td_key()
    if not key:
        logging.warning("TD_API_KEY missing; signal cannot be evaluated")
        return 0.0
    sym = symbol.upper().strip()
    if sym == "XAUUSD":
        sym = "XAU/USD"
    url = "https://api.twelvedata.com/price?" + urllib.parse.urlencode({"symbol": sym, "apikey": key})
    req = urllib.request.Request(url, headers={"User-Agent": "TradingBot/1.0"})
    try:
        data = request_json("twelve_data", req, timeout=12)
        return float(data["price"]) if data.get("price") is not None else 0.0
    except Exception as exc:
        logging.warning("Twelve Data entry price fetch failed for %s (%s)", symbol, type(exc).__name__)
        return 0.0


def _fetch_td_expiry_close(symbol: str, tf: str, expiry_ts: int) -> float:
    SafetyGate.require_market_data()
    key = _td_key()
    # One-minute data limits the expiry-price approximation to at most one bar.
    interval = "1min"
    if not key:
        logging.warning("Missing Twelve Data key or unsupported timeframe %s", tf)
        return 0.0
    sym = symbol.upper().strip()
    if sym == "XAUUSD":
        sym = "XAU/USD"
    end_date = dt.datetime.fromtimestamp(expiry_ts, tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    params = {
        "symbol": sym,
        "interval": interval,
        "outputsize": 10,
        "end_date": end_date,
        "timezone": "UTC",
        "apikey": key,
    }
    url = "https://api.twelvedata.com/time_series?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "TradingBot/1.0"})
    try:
        data = request_json("twelve_data", req, timeout=15)
        values = data.get("values") if isinstance(data, dict) else None
        if not isinstance(values, list):
            logging.warning("Twelve Data returned no candle values for %s %s: %s", sym, tf, data.get("message", "unknown response"))
            return 0.0
        return _select_expiry_candle(values, expiry_ts, int(time.time()), tf)
    except Exception as exc:
        logging.warning("Twelve Data expiry candle fetch failed for %s %s (%s)", symbol, tf, type(exc).__name__)
        return 0.0


_EVALUATION_LEASE_SECONDS = 120
# Set only by explicit lifecycle calls; importing this module stays inert.
_tracker_shutdown_event = threading.Event()
# Serialize lifecycle transitions so a restart cannot revive workers being stopped.
_tracker_lifecycle_lock = threading.RLock()

def _claim_evaluation(row_id: int):
    """Atomically claim one pending evaluation."""
    now = int(time.time())
    token = f"{os.getpid()}:{threading.get_ident()}:{uuid.uuid4().hex}"
    with _connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT result FROM signals WHERE id=?", (row_id,)).fetchone()
        if not row or row[0] != "PENDING":
            return None, 0, True
        claim = conn.execute("SELECT owner, lease_until FROM signal_evaluation_claims WHERE signal_id=?", (row_id,)).fetchone()
        if claim and int(claim[1]) > now:
            return None, max(1, int(claim[1]) - now), False
        conn.execute("INSERT OR REPLACE INTO signal_evaluation_claims(signal_id, owner, lease_until) VALUES(?,?,?)",
                     (row_id, token, now + _EVALUATION_LEASE_SECONDS))
    return token, 0, False


def _complete_evaluation(row_id: int, token: str, exit_price: float, result: str) -> bool:
    """Commit only when this worker still owns the evaluation lease."""
    with _connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        # Read wall time only after acquiring the write lock; a busy wait must
        # not let an expired worker commit using a stale pre-lock timestamp.
        now = int(time.time())
        claim = conn.execute(
            "SELECT owner, lease_until FROM signal_evaluation_claims WHERE signal_id=?",
            (row_id,),
        ).fetchone()
        if not claim or claim[0] != token or int(claim[1]) <= now:
            return False
        cursor = conn.execute("UPDATE signals SET exit_price=?, result=? WHERE id=? AND result='PENDING'",
                              (exit_price if exit_price > 0 else None, result, row_id))
        conn.execute("DELETE FROM signal_evaluation_claims WHERE signal_id=? AND owner=?", (row_id, token))
        return cursor.rowcount == 1


def _release_evaluation(row_id: int, token: str) -> bool:
    """Release a failed worker's lease without touching a newer owner's claim."""
    with _connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            "DELETE FROM signal_evaluation_claims WHERE signal_id=? AND owner=?",
            (row_id, token),
        )
        return cursor.rowcount == 1


def _evaluate_after_expiry(row_id: int, symbol: str, tf: str, direction: str, entry_price: float, expiry_ts: int):
    wait = max(0, expiry_ts + 63 - int(time.time()))
    deadline = time.monotonic() + wait
    while wait:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        # threading.Event.wait() can raise OverflowError for very distant
        # expiries. Bounded waits remain interruptible during shutdown.
        if _tracker_shutdown_event.wait(min(remaining, 24 * 60 * 60)):
            return
        wait = remaining
    unexpected_failures = 0
    while True:
        token, retry_after, done = _claim_evaluation(row_id)
        if done:
            return
        if token is None:
            if _tracker_shutdown_event.wait(max(1, min(retry_after, 30))):
                return
            continue
        try:
            # Three bounded attempts fit comfortably inside the 120-second lease
            # (each provider request has a 15-second timeout). This avoids turning
            # a transient Twelve Data/API hiccup into a permanent NO_DATA result.
            exit_price = 0.0
            for attempt in range(3):
                try:
                    exit_price = _fetch_td_expiry_close(symbol, tf, expiry_ts)
                except Exception as exc:
                    logging.warning(
                        "Expiry-price attempt %s/3 failed for signal #%s (%s)",
                        attempt + 1, row_id, type(exc).__name__,
                    )
                    exit_price = 0.0
                if exit_price > 0:
                    break
                if attempt < 2 and _tracker_shutdown_event.wait(10):
                    return

            if exit_price <= 0 or entry_price <= 0:
                result = "NO_DATA"
            elif (direction == "CALL" and exit_price > entry_price) or (direction == "PUT" and exit_price < entry_price):
                result = "WIN"
            elif exit_price == entry_price:
                result = "TIE"
            else:
                result = "LOSS"
            if _complete_evaluation(row_id, token, exit_price, result):
                logging.info("Signal #%s %s %s -> %s", row_id, symbol, direction, result)
            else:
                logging.info("Signal #%s evaluation claim was superseded", row_id)
        except Exception as exc:
            logging.error("Could not evaluate signal #%s (%s)", row_id, type(exc).__name__)
            # Do not leave a live lease behind after a database/worker error.
            # Retry a few times with backoff; after that the still-PENDING row
            # remains recoverable by resume_pending_signals() on next startup.
            try:
                _release_evaluation(row_id, token)
            except Exception as exc:
                logging.error("Could not release evaluation lease for signal #%s (%s)", row_id, type(exc).__name__)
            unexpected_failures += 1
            if unexpected_failures >= 3:
                logging.error("Signal #%s remains PENDING for recovery on next startup", row_id)
                return
            if _tracker_shutdown_event.wait(5 * (2 ** (unexpected_failures - 1))):
                return
            continue
        return



# A single due-time scheduler and a bounded worker pool replace one sleeping
# thread per pending signal. Delayed signals therefore consume queue entries,
# not worker threads.
_MAX_EVALUATION_WORKERS = 4
_scheduler_condition = threading.Condition()
_scheduler_heap = []
_scheduler_ids = set()
_scheduler_sequence = 0
_scheduler_executor = None
_scheduler_thread = None
_scheduler_inflight = 0


def _forget_scheduled_signal(row_id: int):
    with _scheduler_condition:
        _scheduler_ids.discard(row_id)
        _scheduler_condition.notify_all()


def _evaluation_future_done(row_id: int):
    """Release the in-flight count only after a worker has fully finished."""
    global _scheduler_inflight
    with _scheduler_condition:
        _scheduler_ids.discard(row_id)
        _scheduler_inflight -= 1
        _scheduler_condition.notify_all()


def _scheduler_loop():
    global _scheduler_inflight
    while not _tracker_shutdown_event.is_set():
        with _scheduler_condition:
            while not _scheduler_heap and not _tracker_shutdown_event.is_set():
                _scheduler_condition.wait()
            if _tracker_shutdown_event.is_set():
                return
            due_ts, _, row_id, args = _scheduler_heap[0]
            delay = due_ts - time.time()
            if delay > 0:
                _scheduler_condition.wait(timeout=delay)
                continue
            heapq.heappop(_scheduler_heap)
            executor = _scheduler_executor
            if _tracker_shutdown_event.is_set():
                return
            _scheduler_inflight += 1
        try:
            future = executor.submit(_evaluate_after_expiry, *args)
            future.add_done_callback(
                lambda _future, signal_id=row_id: _evaluation_future_done(signal_id)
            )
        except Exception as exc:
            with _scheduler_condition:
                _scheduler_inflight -= 1
                _scheduler_condition.notify_all()
            logging.error(
                "Could not dispatch evaluation for signal #%s (%s)",
                row_id, type(exc).__name__,
            )
            _forget_scheduled_signal(row_id)


def _schedule_evaluation(
    row_id: int, symbol: str, tf: str, direction: str,
    entry_price: float, expiry_ts: int,
) -> bool:
    """Queue one evaluation without creating a thread per signal."""
    global _scheduler_sequence, _scheduler_executor, _scheduler_thread
    args = (row_id, symbol, tf, direction, entry_price, expiry_ts)
    with _scheduler_condition:
        if _tracker_shutdown_event.is_set() or row_id in _scheduler_ids:
            return False
        _scheduler_ids.add(row_id)
        _scheduler_sequence += 1
        heapq.heappush(
            _scheduler_heap,
            (max(time.time(), expiry_ts + 63), _scheduler_sequence, row_id, args),
        )
        if _scheduler_executor is None:
            _scheduler_executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=_MAX_EVALUATION_WORKERS,
                thread_name_prefix="signal-eval",
            )
        if _scheduler_thread is None or not _scheduler_thread.is_alive():
            _scheduler_thread = threading.Thread(
                target=_scheduler_loop,
                name="signal-scheduler",
                daemon=True,
            )
            _scheduler_thread.start()
        _scheduler_condition.notify()
    return True

def init_db():
    with _connection() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS signals (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, bot TEXT, symbol TEXT, tf TEXT, direction TEXT, entry_price REAL, exit_price REAL, result TEXT, reason TEXT, decision_ts INTEGER)"
        )
        columns = {row[1] for row in conn.execute("PRAGMA table_info(signals)")}
        if "decision_ts" not in columns:
            conn.execute("ALTER TABLE signals ADD COLUMN decision_ts INTEGER")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS signal_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                signal_id INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                event_ts INTEGER NOT NULL,
                quote_ts INTEGER,
                decision_ts INTEGER,
                bot TEXT,
                symbol TEXT,
                tf TEXT,
                direction TEXT,
                entry_price REAL,
                exit_price REAL,
                result TEXT,
                reason TEXT
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_signal_events_signal_time "
            "ON signal_events(signal_id, event_ts, event_id)"
        )
        conn.execute(
            """CREATE TRIGGER IF NOT EXISTS signal_events_no_update
               BEFORE UPDATE ON signal_events
               BEGIN SELECT RAISE(ABORT, 'signal_events is append-only'); END"""
        )
        conn.execute(
            """CREATE TRIGGER IF NOT EXISTS signal_events_no_delete
               BEFORE DELETE ON signal_events
               BEGIN SELECT RAISE(ABORT, 'signal_events is append-only'); END"""
        )
        conn.execute(
            """CREATE TRIGGER IF NOT EXISTS signals_event_after_insert
               AFTER INSERT ON signals
               BEGIN
                   INSERT INTO signal_events(
                       signal_id, event_type, event_ts, quote_ts, decision_ts,
                       bot, symbol, tf, direction, entry_price, exit_price,
                       result, reason
                   ) VALUES (
                       NEW.id, 'SIGNAL_RECORDED',
                       CAST(strftime('%s','now') AS INTEGER), NEW.ts,
                       NEW.decision_ts, NEW.bot, NEW.symbol, NEW.tf,
                       NEW.direction, NEW.entry_price, NEW.exit_price,
                       NEW.result, NEW.reason
                   );
               END"""
        )
        conn.execute(
            """CREATE TRIGGER IF NOT EXISTS signals_event_after_evaluation
               AFTER UPDATE OF exit_price, result ON signals
               WHEN OLD.exit_price IS NOT NEW.exit_price
                 OR OLD.result IS NOT NEW.result
               BEGIN
                   INSERT INTO signal_events(
                       signal_id, event_type, event_ts, quote_ts, decision_ts,
                       bot, symbol, tf, direction, entry_price, exit_price,
                       result, reason
                   ) VALUES (
                       NEW.id, 'SIGNAL_EVALUATED',
                       CAST(strftime('%s','now') AS INTEGER), NEW.ts,
                       NEW.decision_ts, NEW.bot, NEW.symbol, NEW.tf,
                       NEW.direction, NEW.entry_price, NEW.exit_price,
                       NEW.result, NEW.reason
                   );
               END"""
        )
        # Preserve a one-time snapshot of rows that predate the event ledger.
        conn.execute(
            """INSERT INTO signal_events(
                   signal_id, event_type, event_ts, quote_ts, decision_ts,
                   bot, symbol, tf, direction, entry_price, exit_price,
                   result, reason
               )
               SELECT s.id, 'LEGACY_SNAPSHOT',
                      CAST(strftime('%s','now') AS INTEGER), s.ts,
                      s.decision_ts, s.bot, s.symbol, s.tf, s.direction,
                      s.entry_price, s.exit_price, s.result, s.reason
               FROM signals AS s
               WHERE NOT EXISTS (
                   SELECT 1 FROM signal_events AS e
                   WHERE e.signal_id = s.id
                     AND e.event_type = 'LEGACY_SNAPSHOT'
               )"""
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_signals_bot_recent ON signals(bot, symbol, tf, direction, ts)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_signals_pending ON signals(result, ts)")
        conn.execute("CREATE TABLE IF NOT EXISTS signal_evaluation_claims (signal_id INTEGER PRIMARY KEY, owner TEXT NOT NULL, lease_until INTEGER NOT NULL)")


def resume_pending_signals():
    """Queue persisted pending signals; call only during explicit startup."""
    init_db()
    with _connection() as conn:
        rows = conn.execute(
            "SELECT id,ts,symbol,tf,direction,entry_price FROM signals WHERE result='PENDING'"
        ).fetchall()
    scheduled = 0
    for row_id, ts, symbol, tf, direction, entry in rows:
        expiry = _expiry_timestamp(ts, tf)
        scheduled += bool(_schedule_evaluation(row_id, symbol, tf, direction, entry, expiry))
    return scheduled


def start_tracker():
    """Initialize storage and resume pending evaluations during application startup."""
    with _tracker_lifecycle_lock:
        with _scheduler_condition:
            # A nonblocking shutdown may have returned while old workers are
            # still unwinding. Keep the stop event set until every future ends.
            while _tracker_shutdown_event.is_set() and _scheduler_inflight:
                _scheduler_condition.wait()
            _tracker_shutdown_event.clear()
        try:
            return resume_pending_signals()
        except Exception:
            shutdown_tracker()
            raise


def shutdown_tracker(wait: bool = True):
    """Stop scheduling and drain/cancel workers; safe to call more than once."""
    global _scheduler_executor, _scheduler_thread
    # Keep the lifecycle lock until the old executor has fully shut down. If a
    # restart cleared the shared stop event before this point, old workers could
    # resume and overlap the new scheduler.
    with _tracker_lifecycle_lock:
        with _scheduler_condition:
            _tracker_shutdown_event.set()
            _scheduler_heap.clear()
            _scheduler_ids.clear()
            thread = _scheduler_thread
            executor = _scheduler_executor
            _scheduler_thread = None
            _scheduler_executor = None
            _scheduler_condition.notify_all()
        if thread is not None and thread is not threading.current_thread():
            thread.join()
        if executor is not None:
            executor.shutdown(wait=wait, cancel_futures=True)


def record_signal(
    bot: str, symbol: str, tf: str, direction: str, reason: str = "",
    signal_ts: int | None = None,
    outbox_items: list[tuple[str, dict]] | None = None,
):
    """Record the quote-received time separately from when the signal was confirmed."""
    tf = tf if tf == "1M" else str(tf).lower()
    direction = str(direction).upper()
    if direction not in ("CALL", "PUT"):
        return False
    # Capture decision time before any blocking provider request. Callers pass
    # the timestamp at the point the final direction is confirmed.
    decision_ts = int(signal_ts if signal_ts is not None else time.time())
    init_db()
    duration = TF_SECONDS.get(tf, 300)
    # Fetch outside the write transaction; timestamp immediately after the quote
    # response is received so expiry is anchored to the recorded entry quote.
    entry = _fetch_td_live_price(symbol)
    entry_ts = int(time.time())
    if entry <= 0:
        logging.warning("Skipping %s: no valid entry price", symbol)
        return False
    # Initialize the shared schema before opening the signal write transaction.
    if outbox_items:
        init_outbox(DB_PATH)
    # Signal persistence and all delivery intents commit or roll back together.
    expiry = _expiry_timestamp(entry_ts, tf)
    with _connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        duplicate = conn.execute(
            "SELECT id FROM signals WHERE bot=? AND symbol=? AND tf=? AND direction=? AND ts>? LIMIT 1",
            (bot, symbol, tf, direction, entry_ts - int(duration * 0.85)),
        ).fetchone()
        is_new = duplicate is None
        if is_new:
            cur = conn.execute(
                "INSERT INTO signals(ts,bot,symbol,tf,direction,entry_price,result,reason,decision_ts) VALUES(?,?,?,?,?,?,?,?,?)",
                (entry_ts, bot, symbol, tf, direction, entry, "PENDING", str(reason)[:250], decision_ts),
            )
            row_id = int(cur.lastrowid)
        else:
            row_id = int(duplicate[0])
        for delivery_key, payload in outbox_items or ():
            enqueue_in_transaction(
                conn, f"signal:{row_id}:{delivery_key}", payload
            )
    if is_new:
        _schedule_evaluation(row_id, symbol, tf, direction, entry, expiry)
    return True

