"""SQLite-backed, explicitly-driven at-least-once delivery outbox.

No worker, thread, network client, or database is started at import time.
Call dispatch_pending() from an application lifecycle that the operator has
explicitly enabled. Payloads must be JSON-serializable and contain only the
minimum data needed by the delivery adapter.
"""
from __future__ import annotations

import asyncio
import json
import os
from contextlib import closing, contextmanager
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable


class OutboxError(RuntimeError):
    """Safe outbox error without database or provider details."""


def _connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    if os.name == "posix":
        # The outbox can contain private Telegram chat IDs and message payloads.
        os.chmod(path, 0o600)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


@contextmanager
def _managed_connection(db_path: str | Path):
    with closing(_connect(db_path)) as conn:
        with conn:
            yield conn


def init_outbox(db_path: str | Path) -> None:
    """Create the outbox schema. Safe to call repeatedly."""
    with _managed_connection(db_path) as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS delivery_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                idempotency_key TEXT NOT NULL UNIQUE,
                payload_json TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending'
                    CHECK(state IN ('pending', 'inflight', 'delivered', 'dead')),
                attempts INTEGER NOT NULL DEFAULT 0,
                available_at INTEGER NOT NULL,
                lease_owner TEXT,
                lease_until INTEGER,
                created_at INTEGER NOT NULL,
                delivered_at INTEGER,
                last_error TEXT
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_delivery_outbox_due "
            "ON delivery_outbox(state, available_at, lease_until, id)"
        )


def enqueue_in_transaction(
    conn: sqlite3.Connection,
    idempotency_key: str,
    payload: dict[str, Any],
    *,
    now: int | None = None,
) -> int:
    """Insert an outbox item using the caller's existing SQLite transaction.

    The caller must initialize the outbox schema before beginning its
    transaction. This function never commits, rolls back, or closes conn.
    """
    if not idempotency_key or not idempotency_key.strip():
        raise ValueError("idempotency_key must not be empty")
    if not isinstance(payload, dict):
        raise TypeError("payload must be a dictionary")
    try:
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
    except (TypeError, ValueError):
        raise ValueError("payload must be JSON serializable") from None
    timestamp = int(time.time()) if now is None else int(now)
    conn.execute(
        """INSERT OR IGNORE INTO delivery_outbox
           (idempotency_key, payload_json, available_at, created_at)
           VALUES (?, ?, ?, ?)""",
        (idempotency_key, encoded, timestamp, timestamp),
    )
    row = conn.execute(
        "SELECT id, payload_json FROM delivery_outbox WHERE idempotency_key=?",
        (idempotency_key,),
    ).fetchone()
    if row is None or row[1] != encoded:
        raise OutboxError("Idempotency key was reused with a different payload")
    return int(row[0])


def enqueue(
    db_path: str | Path,
    idempotency_key: str,
    payload: dict[str, Any],
    *,
    now: int | None = None,
) -> int:
    """Persist one delivery intent; repeated keys return the original row."""
    init_outbox(db_path)
    with _managed_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        return enqueue_in_transaction(conn, idempotency_key, payload, now=now)


def claim_pending(
    db_path: str | Path,
    *,
    limit: int = 20,
    lease_seconds: int = 60,
    max_attempts: int = 8,
    now: int | None = None,
) -> list[dict[str, Any]]:
    """Atomically lease due work; expired leases are recoverable after restart."""
    if limit < 1 or lease_seconds < 1 or max_attempts < 1:
        raise ValueError("limit, lease_seconds, and max_attempts must be positive")
    # Keep lease deadlines sub-second precise; integer truncation can make a
    # short lease expire before its heartbeat has a chance to renew it.
    timestamp = float(time.time()) if now is None else float(now)
    owner = uuid.uuid4().hex
    init_outbox(db_path)
    claimed: list[dict[str, Any]] = []
    with _managed_connection(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """UPDATE delivery_outbox
               SET state='dead', lease_owner=NULL, lease_until=NULL,
                   last_error=COALESCE(last_error, 'retry limit reached')
               WHERE attempts >= ? AND (
                   (state='pending' AND available_at <= ?)
                   OR (state='inflight' AND lease_until <= ?)
               )""",
            (max_attempts, timestamp, timestamp),
        )
        rows = conn.execute(
            """SELECT id, payload_json, attempts
               FROM delivery_outbox
               WHERE attempts < ? AND (
                   (state='pending' AND available_at <= ?)
                   OR (state='inflight' AND lease_until <= ?)
               )
               ORDER BY id LIMIT ?""",
            (max_attempts, timestamp, timestamp, limit),
        ).fetchall()
        for row in rows:
            cursor = conn.execute(
                """UPDATE delivery_outbox
                   SET state='inflight', attempts=attempts+1,
                       lease_owner=?, lease_until=?
                   WHERE id=? AND attempts=?""",
                (owner, timestamp + lease_seconds, row["id"], row["attempts"]),
            )
            if cursor.rowcount == 1:
                claimed.append({
                    "id": int(row["id"]),
                    "payload": json.loads(row["payload_json"]),
                    "attempt": int(row["attempts"]) + 1,
                    "lease_owner": owner,
                })
    return claimed


def renew_leases(
    db_path: str | Path,
    item_ids: list[int],
    lease_owner: str,
    *,
    lease_seconds: int,
    now: int | None = None,
) -> int:
    """Extend leases still owned and unexpired by this dispatcher."""
    if lease_seconds < 1:
        raise ValueError("lease_seconds must be positive")
    if not item_ids:
        return 0
    renewed = 0
    with _managed_connection(db_path) as conn:
        # Acquire the write lock before reading wall time. Otherwise a busy
        # database can make a stale pre-lock timestamp revive an expired lease.
        conn.execute("BEGIN IMMEDIATE")
        timestamp = float(time.time()) if now is None else float(now)
        for item_id in item_ids:
            cursor = conn.execute(
                """UPDATE delivery_outbox SET lease_until=?
                   WHERE id=? AND state='inflight' AND lease_owner=?
                     AND lease_until > ?""",
                (timestamp + lease_seconds, item_id, lease_owner, timestamp),
            )
            renewed += cursor.rowcount
    return renewed


async def _keep_claimed_leases_alive(
    db_path: str | Path,
    items: list[dict[str, Any]],
    *,
    lease_seconds: int,
    stop_event: asyncio.Event,
) -> None:
    """Renew the whole claimed batch while sequential remote sends are pending."""
    if not items:
        return
    item_ids = [int(item["id"]) for item in items]
    owner = str(items[0]["lease_owner"])
    interval = max(0.1, lease_seconds / 3)
    while True:
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
            return
        except asyncio.TimeoutError:
            try:
                await asyncio.to_thread(
                    renew_leases, db_path, item_ids, owner,
                    lease_seconds=lease_seconds,
                )
            except Exception as exc:
                # Never log paths, payloads, or database exception text.
                import logging
                logging.warning("Outbox lease renewal failed (%s)", type(exc).__name__)


def mark_delivered(
    db_path: str | Path, item_id: int, lease_owner: str, *, now: int | None = None
) -> bool:
    with _managed_connection(db_path) as conn:
        # The timestamp must describe the instant after SQLite grants the
        # write lock, not the instant before a potentially long busy wait.
        conn.execute("BEGIN IMMEDIATE")
        timestamp = float(time.time()) if now is None else float(now)
        cursor = conn.execute(
            """UPDATE delivery_outbox
               SET state='delivered', delivered_at=?, lease_owner=NULL,
                   lease_until=NULL, last_error=NULL
               WHERE id=? AND state='inflight' AND lease_owner=?
                 AND lease_until > ?""",
            (timestamp, item_id, lease_owner, timestamp),
        )
        return cursor.rowcount == 1


def release_for_retry(
    db_path: str | Path,
    item_id: int,
    lease_owner: str,
    *,
    error_type: str,
    retry_delay: int,
    max_attempts: int = 8,
) -> bool:
    """Release only the current lease; store an exception type, never its text."""
    if retry_delay < 0 or max_attempts < 1:
        raise ValueError("retry_delay must be nonnegative and max_attempts positive")
    safe_error = "".join(ch for ch in str(error_type) if ch.isalnum() or ch in "._-")[:80]
    with _managed_connection(db_path) as conn:
        # Serialize with claim/renew/ack operations, then evaluate expiry.
        conn.execute("BEGIN IMMEDIATE")
        timestamp = time.time()
        row = conn.execute(
            """SELECT attempts FROM delivery_outbox
               WHERE id=? AND state='inflight' AND lease_owner=?
                 AND lease_until > ?""",
            (item_id, lease_owner, timestamp),
        ).fetchone()
        if row is None:
            return False
        dead = int(row["attempts"]) >= max_attempts
        cursor = conn.execute(
            """UPDATE delivery_outbox
               SET state=?, available_at=?, lease_owner=NULL, lease_until=NULL,
                   last_error=?
               WHERE id=? AND state='inflight' AND lease_owner=?
                 AND lease_until > ?""",
            ("dead" if dead else "pending", timestamp + retry_delay, safe_error,
             item_id, lease_owner, timestamp),
        )
        return cursor.rowcount == 1


async def dispatch_pending(
    db_path: str | Path,
    sender: Callable[[dict[str, Any]], Awaitable[None]],
    *,
    limit: int = 20,
    lease_seconds: int = 60,
    max_attempts: int = 8,
) -> dict[str, int]:
    """Attempt a bounded batch. Delivery is at-least-once, not exactly-once.

    A process can crash after the remote service accepts a message but before
    the local delivered marker commits; that message may be retried. The sender
    should use a provider idempotency feature when available.
    """
    items = await asyncio.to_thread(
        claim_pending, db_path, limit=limit, lease_seconds=lease_seconds,
        max_attempts=max_attempts,
    )
    delivered = retried = 0
    stop_renewal = asyncio.Event()
    renewal_task = asyncio.create_task(
        _keep_claimed_leases_alive(
            db_path, items, lease_seconds=lease_seconds,
            stop_event=stop_renewal,
        )
    )
    try:
        for item in items:
            try:
                await sender(item["payload"])
            except Exception as exc:
                delay = min(3600, 2 ** min(item["attempt"], 10))
                await asyncio.to_thread(
                    release_for_retry, db_path, item["id"], item["lease_owner"],
                    error_type=type(exc).__name__, retry_delay=delay,
                    max_attempts=max_attempts,
                )
                retried += 1
                continue
            marked = await asyncio.to_thread(
                mark_delivered, db_path, item["id"], item["lease_owner"]
            )
            if not marked:
                raise OutboxError("Delivery completed but its lease was no longer owned")
            delivered += 1
    finally:
        stop_renewal.set()
        await renewal_task
    return {"claimed": len(items), "delivered": delivered, "retried": retried}
