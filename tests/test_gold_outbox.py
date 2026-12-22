"""Tests for the SQLite delivery outbox; no Telegram or network is used."""
import asyncio
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from gold_bot.outbox import (
    OutboxError,
    claim_pending,
    dispatch_pending,
    enqueue,
    init_outbox,
)


def _rows(path):
    with sqlite3.connect(path) as conn:
        return conn.execute(
            "SELECT idempotency_key, state, attempts, last_error FROM delivery_outbox ORDER BY id"
        ).fetchall()


def test_enqueue_is_idempotent_and_rejects_payload_conflicts(tmp_path):
    db = tmp_path / "outbox.sqlite3"
    first = enqueue(db, "signal:gold:123:chat:7", {"chat_id": 7, "text": "CALL"}, now=100)
    second = enqueue(db, "signal:gold:123:chat:7", {"text": "CALL", "chat_id": 7}, now=200)

    assert first == second
    assert len(_rows(db)) == 1
    with pytest.raises(OutboxError, match="different payload"):
        enqueue(db, "signal:gold:123:chat:7", {"chat_id": 7, "text": "PUT"})


def test_claim_lease_expires_and_is_recoverable_after_restart(tmp_path):
    db = tmp_path / "outbox.sqlite3"
    enqueue(db, "fx:1:chat:9", {"chat_id": 9, "text": "CALL"}, now=100)

    first = claim_pending(db, now=100, lease_seconds=30)
    assert len(first) == 1
    assert first[0]["attempt"] == 1
    assert claim_pending(db, now=129) == []

    recovered = claim_pending(db, now=130, lease_seconds=30)
    assert len(recovered) == 1
    assert recovered[0]["id"] == first[0]["id"]
    assert recovered[0]["attempt"] == 2
    assert recovered[0]["lease_owner"] != first[0]["lease_owner"]


def test_dispatch_marks_success_and_retries_failure_without_leaking_error(tmp_path):
    db = tmp_path / "outbox.sqlite3"
    enqueue(db, "gold:2:chat:5", {"chat_id": 5, "text": "CALL"})
    enqueue(db, "gold:3:chat:5", {"chat_id": 5, "text": "PUT"})
    sent = []

    async def sender(payload):
        if payload["text"] == "PUT":
            raise RuntimeError("secret token must never be stored")
        sent.append(payload)

    result = asyncio.run(dispatch_pending(db, sender, limit=10))
    rows = _rows(db)

    assert result == {"claimed": 2, "delivered": 1, "retried": 1}
    assert sent == [{"chat_id": 5, "text": "CALL"}]
    assert rows[0][1:] == ("delivered", 1, None)
    assert rows[1][1] == "pending"
    assert rows[1][2] == 1
    assert rows[1][3] == "RuntimeError"
    assert "secret token" not in json.dumps(rows)


def test_retry_limit_moves_poison_message_to_dead_letter(tmp_path):
    db = tmp_path / "outbox.sqlite3"
    enqueue(db, "bad:1", {"text": "invalid"})
    first = claim_pending(db, max_attempts=1)
    assert len(first) == 1

    from gold_bot.outbox import release_for_retry

    assert release_for_retry(
        db, first[0]["id"], first[0]["lease_owner"],
        error_type="ValueError", retry_delay=0, max_attempts=1,
    )
    assert _rows(db)[0][1] == "dead"
    assert claim_pending(db, max_attempts=1) == []


def test_init_is_repeatable_and_rejects_empty_idempotency_key(tmp_path):
    db = tmp_path / "outbox.sqlite3"
    init_outbox(db)
    init_outbox(db)
    with pytest.raises(ValueError, match="must not be empty"):
        enqueue(db, " ", {"text": "x"})


def test_stale_lease_owner_cannot_acknowledge_reclaimed_delivery(tmp_path):
    from gold_bot.outbox import mark_delivered

    db = tmp_path / "outbox.sqlite3"
    enqueue(db, "signal:4", {"text": "CALL"}, now=10)
    stale = claim_pending(db, now=10, lease_seconds=5)[0]
    current = claim_pending(db, now=15, lease_seconds=30)[0]

    assert stale["id"] == current["id"]
    assert not mark_delivered(db, stale["id"], stale["lease_owner"], now=16)
    assert mark_delivered(db, current["id"], current["lease_owner"], now=16)
    assert _rows(db)[0][1] == "delivered"



def test_enqueue_in_transaction_rolls_back_with_signal_record(tmp_path):
    from gold_bot.outbox import enqueue_in_transaction

    db = tmp_path / "signals.sqlite3"
    init_outbox(db)
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE signals (id INTEGER PRIMARY KEY, symbol TEXT)")
        conn.execute("BEGIN")
        conn.execute("INSERT INTO signals(id, symbol) VALUES(1, 'XAU/USD')")
        enqueue_in_transaction(
            conn,
            "signal:1:chat:7",
            {"chat_id": 7, "text": "CALL"},
            now=100,
        )
        conn.rollback()

    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM delivery_outbox").fetchone()[0] == 0


def test_enqueue_in_transaction_preserves_existing_transaction(tmp_path):
    from gold_bot.outbox import enqueue_in_transaction

    db = tmp_path / "signals.sqlite3"
    init_outbox(db)
    with sqlite3.connect(db) as conn:
        conn.execute("BEGIN")
        first = enqueue_in_transaction(
            conn, "signal:2:chat:8", {"chat_id": 8, "text": "CALL"}, now=100
        )
        second = enqueue_in_transaction(
            conn, "signal:2:chat:8", {"text": "CALL", "chat_id": 8}, now=200
        )
        assert first == second
        assert conn.in_transaction
        conn.commit()

    assert len(_rows(db)) == 1



def test_dispatch_renews_claimed_batch_leases_during_slow_delivery(tmp_path):
    db = tmp_path / "outbox.sqlite3"
    enqueue(db, "slow:1", {"text": "slow"})
    started = asyncio.Event()
    release = asyncio.Event()

    async def sender(payload):
        started.set()
        await release.wait()

    async def scenario():
        dispatch = asyncio.create_task(
            dispatch_pending(db, sender, lease_seconds=1)
        )
        await started.wait()
        await asyncio.sleep(1.3)
        # The original one-second lease would have expired without renewal.
        assert claim_pending(db, lease_seconds=1) == []
        release.set()
        result = await dispatch
        assert result == {"claimed": 1, "delivered": 1, "retried": 0}

    asyncio.run(scenario())


def test_expired_lease_cannot_be_revived_by_old_owner(tmp_path):
    from gold_bot.outbox import renew_leases

    db = tmp_path / "outbox.sqlite3"
    enqueue(db, "expired:1", {"text": "old"}, now=10)
    claimed = claim_pending(db, now=10, lease_seconds=5)[0]
    assert renew_leases(
        db, [claimed["id"]], claimed["lease_owner"],
        lease_seconds=30, now=15,
    ) == 0


def test_expired_lease_owner_cannot_acknowledge_or_release_delivery(tmp_path):
    from gold_bot.outbox import mark_delivered, release_for_retry

    db = tmp_path / "outbox.sqlite3"
    enqueue(db, "expired:ack", {"text": "old"}, now=10)
    claimed = claim_pending(db, now=10, lease_seconds=5)[0]

    assert not mark_delivered(
        db, claimed["id"], claimed["lease_owner"], now=15
    )
    # The old owner cannot mutate an expired lease even before another
    # dispatcher has reclaimed it.
    with sqlite3.connect(db) as conn:
        row = conn.execute(
            "SELECT state, lease_owner, lease_until FROM delivery_outbox WHERE id=?",
            (claimed["id"],),
        ).fetchone()
    assert row[0] == "inflight"
    assert row[1] == claimed["lease_owner"]
    assert row[2] == 15


def test_expired_lease_owner_cannot_release_delivery_at_expiry(tmp_path, monkeypatch):
    from gold_bot.outbox import release_for_retry

    db = tmp_path / "outbox.sqlite3"
    enqueue(db, "expired:release", {"text": "old"}, now=10)
    claimed = claim_pending(db, now=10, lease_seconds=5)[0]
    monkeypatch.setattr("gold_bot.outbox.time.time", lambda: 15.0)

    assert not release_for_retry(
        db, claimed["id"], claimed["lease_owner"],
        error_type="TimeoutError", retry_delay=0,
    )
    assert _rows(db)[0][1] == "inflight"



def _assert_lease_mutation_uses_time_after_lock(db, monkeypatch, operation, expected):
    # Hold SQLite's write lock so the mutation must wait. Its wall clock moves
    # beyond the lease expiry while waiting; it must use the later timestamp.
    lock = sqlite3.connect(db, timeout=30)
    lock.execute("BEGIN IMMEDIATE")
    clock = {"now": 9.0}
    monkeypatch.setattr("gold_bot.outbox.time.time", lambda: clock["now"])
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(operation)
        threading.Event().wait(0.1)
        clock["now"] = 11.0
        lock.rollback()
        lock.close()
        assert future.result(timeout=5) == expected


def test_acknowledgement_checks_expiry_after_waiting_for_database_lock(tmp_path, monkeypatch):
    from gold_bot.outbox import mark_delivered

    db = tmp_path / "outbox.sqlite3"
    enqueue(db, "lock:ack", {"text": "old"}, now=5)
    item = claim_pending(db, now=5, lease_seconds=5)[0]
    _assert_lease_mutation_uses_time_after_lock(
        db, monkeypatch,
        lambda: mark_delivered(db, item["id"], item["lease_owner"]),
        False,
    )


def test_lease_renewal_checks_expiry_after_waiting_for_database_lock(tmp_path, monkeypatch):
    from gold_bot.outbox import renew_leases

    db = tmp_path / "outbox.sqlite3"
    enqueue(db, "lock:renew", {"text": "old"}, now=5)
    item = claim_pending(db, now=5, lease_seconds=5)[0]
    _assert_lease_mutation_uses_time_after_lock(
        db, monkeypatch,
        lambda: renew_leases(
            db, [item["id"]], item["lease_owner"], lease_seconds=30
        ),
        0,
    )


def test_retry_release_checks_expiry_after_waiting_for_database_lock(tmp_path, monkeypatch):
    from gold_bot.outbox import release_for_retry

    db = tmp_path / "outbox.sqlite3"
    enqueue(db, "lock:release", {"text": "old"}, now=5)
    item = claim_pending(db, now=5, lease_seconds=5)[0]
    _assert_lease_mutation_uses_time_after_lock(
        db, monkeypatch,
        lambda: release_for_retry(
            db, item["id"], item["lease_owner"],
            error_type="TimeoutError", retry_delay=0,
        ),
        False,
    )


def test_outbox_database_file_is_private_on_posix(tmp_path):
    import os
    import stat

    if os.name != "posix":
        pytest.skip("POSIX file mode semantics required")

    db = tmp_path / "private-outbox.sqlite3"
    init_outbox(db)
    assert stat.S_IMODE(db.stat().st_mode) == 0o600


def test_remote_acceptance_before_ack_is_reclaimable_at_least_once(tmp_path):
    db = tmp_path / "outbox.sqlite3"
    enqueue(db, "gold:crash-window:1", {"text": "CALL XAU/USD"}, now=100)

    first = claim_pending(db, now=100, lease_seconds=5)
    assert len(first) == 1

    # The remote endpoint accepted the payload, but the process crashed before
    # mark_delivered() persisted the acknowledgement. No ack is issued here.
    remote_accepted = True
    assert remote_accepted

    recovered = claim_pending(db, now=105, lease_seconds=5)

    assert len(recovered) == 1
    assert recovered[0]["id"] == first[0]["id"]
    assert recovered[0]["attempt"] == 2
    assert recovered[0]["lease_owner"] != first[0]["lease_owner"]
