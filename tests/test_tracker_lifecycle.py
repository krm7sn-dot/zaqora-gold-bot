"""Regression tests for explicit, import-safe signal tracker lifecycle."""
from __future__ import annotations

import importlib.util
import sqlite3
import threading
import urllib.request
from pathlib import Path
from unittest.mock import patch

import pytest


ROOT = Path(__file__).resolve().parents[1]
TRACKERS = (
    ROOT / "gold_bot" / "signal_tracker.py",
    ROOT / "qawi_bot" / "signal_tracker.py",
)


@pytest.mark.parametrize("tracker_path", TRACKERS, ids=("gold", "forex"))
def test_import_does_not_open_database_start_threads_or_call_network(tracker_path):
    module_name = f"isolated_tracker_{tracker_path.parent.name}"
    spec = importlib.util.spec_from_file_location(module_name, tracker_path)
    module = importlib.util.module_from_spec(spec)

    with (
        patch.object(sqlite3, "connect", side_effect=AssertionError("database opened during import")),
        patch.object(threading.Thread, "start", side_effect=AssertionError("thread started during import")),
        patch.object(urllib.request, "urlopen", side_effect=AssertionError("network called during import")),
    ):
        spec.loader.exec_module(module)

    assert callable(module.start_tracker)
    assert callable(module.shutdown_tracker)


@pytest.mark.parametrize("tracker_path", TRACKERS, ids=("gold", "forex"))
def test_tracker_resume_occurs_only_after_explicit_start_and_shutdown_is_idempotent(tracker_path):
    module_name = f"lifecycle_tracker_{tracker_path.parent.name}"
    spec = importlib.util.spec_from_file_location(module_name, tracker_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    with patch.object(module, "resume_pending_signals", return_value=3) as resume:
        assert module.start_tracker() == 3
        resume.assert_called_once_with()

    module.shutdown_tracker()
    module.shutdown_tracker()



@pytest.mark.parametrize("tracker_path", TRACKERS, ids=("gold", "forex"))
def test_restart_waits_until_previous_executor_has_stopped(tracker_path):
    module_name = f"serialized_tracker_{tracker_path.parent.name}"
    spec = importlib.util.spec_from_file_location(module_name, tracker_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    shutdown_entered = threading.Event()
    allow_shutdown = threading.Event()
    resume_called = threading.Event()

    class BlockingExecutor:
        def shutdown(self, *, wait, cancel_futures):
            assert wait is True
            assert cancel_futures is True
            shutdown_entered.set()
            assert allow_shutdown.wait(timeout=2)

    module._scheduler_executor = BlockingExecutor()
    with patch.object(module, "resume_pending_signals", side_effect=lambda: resume_called.set() or 0):
        stopping = threading.Thread(target=module.shutdown_tracker)
        stopping.start()
        assert shutdown_entered.wait(timeout=2)

        restarting = threading.Thread(target=module.start_tracker)
        restarting.start()
        # The new start must not clear the shared stop event while the previous
        # executor is still shutting down.
        assert not resume_called.wait(timeout=0.05)
        assert restarting.is_alive()

        allow_shutdown.set()
        stopping.join(timeout=2)
        restarting.join(timeout=2)

    assert not stopping.is_alive()
    assert not restarting.is_alive()
    assert resume_called.is_set()
    assert not module._tracker_shutdown_event.is_set()
    module.shutdown_tracker()



@pytest.mark.parametrize("tracker_path", TRACKERS, ids=("gold", "forex"))
def test_nonblocking_shutdown_keeps_restart_waiting_for_old_workers(tracker_path):
    module_name = f"nonblocking_tracker_{tracker_path.parent.name}"
    spec = importlib.util.spec_from_file_location(module_name, tracker_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class NonBlockingExecutor:
        def shutdown(self, *, wait, cancel_futures):
            assert wait is False
            assert cancel_futures is True

    module._scheduler_executor = NonBlockingExecutor()
    module._scheduler_inflight = 1
    module.shutdown_tracker(wait=False)
    assert module._tracker_shutdown_event.is_set()

    resume_called = threading.Event()
    with patch.object(module, "resume_pending_signals", side_effect=lambda: resume_called.set() or 0):
        restarting = threading.Thread(target=module.start_tracker)
        restarting.start()
        assert not resume_called.wait(timeout=0.05)
        assert restarting.is_alive()
        assert module._tracker_shutdown_event.is_set()

        # Simulate the old worker's completion callback.
        module._evaluation_future_done(42)
        restarting.join(timeout=2)

    assert not restarting.is_alive()
    assert resume_called.is_set()
    assert not module._tracker_shutdown_event.is_set()
    module.shutdown_tracker()


@pytest.mark.parametrize("tracker_path", TRACKERS, ids=("gold", "forex"))
def test_tracker_connection_context_always_closes_sqlite_connection(tracker_path):
    module_name = f"closing_tracker_{tracker_path.parent.name}"
    spec = importlib.util.spec_from_file_location(module_name, tracker_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    connection = sqlite3.connect(":memory:")
    with patch.object(module, "_connect", return_value=connection):
        with module._connection() as conn:
            conn.execute("CREATE TABLE sample (value INTEGER)")
            conn.execute("INSERT INTO sample VALUES (1)")

    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connection.execute("SELECT 1")


@pytest.mark.parametrize("tracker_path", TRACKERS, ids=("gold", "forex"))
def test_tracker_init_creates_database_parent_and_releases_file(tracker_path, tmp_path, monkeypatch):
    module_name = f"database_init_tracker_{tracker_path.parent.name}"
    spec = importlib.util.spec_from_file_location(module_name, tracker_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    database = tmp_path / tracker_path.parent.name / "nested" / "signals.sqlite3"
    monkeypatch.setattr(module, "DB_PATH", database)
    module.init_db()
    assert database.is_file()
    # Windows refuses to unlink an open SQLite file; success confirms init_db closed it.
    database.unlink()
    assert not database.exists()


@pytest.mark.parametrize("tracker_path", TRACKERS, ids=("gold", "forex"))
def test_stats_snapshot_releases_database_connection(tracker_path, tmp_path, monkeypatch):
    module_name = f"stats_snapshot_tracker_{tracker_path.parent.name}"
    spec = importlib.util.spec_from_file_location(module_name, tracker_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    database = tmp_path / tracker_path.parent.name / "stats.sqlite3"
    monkeypatch.setattr(module, "DB_PATH", database)
    module.init_db()
    opened = []

    def tracked_connect():
        connection = sqlite3.connect(str(database), timeout=30)
        opened.append(connection)
        return connection

    monkeypatch.setattr(module, "_connect", tracked_connect)
    grouped, last5 = module.fetch_stats_snapshot()

    assert grouped == []
    assert last5 == []
    assert len(opened) == 2  # schema initialization and the stats read
    for connection in opened:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")


@pytest.mark.parametrize("tracker_path", TRACKERS, ids=("gold", "forex"))
def test_signal_event_ledger_is_append_only_and_captures_evaluation(
    tracker_path, tmp_path, monkeypatch
):
    module_name = f"append_only_tracker_{tracker_path.parent.name}"
    spec = importlib.util.spec_from_file_location(module_name, tracker_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    database = tmp_path / tracker_path.parent.name / "events.sqlite3"
    monkeypatch.setattr(module, "DB_PATH", database)
    module.init_db()

    with sqlite3.connect(str(database)) as connection:
        cursor = connection.execute(
            """INSERT INTO signals(
                ts, bot, symbol, tf, direction, entry_price,
                exit_price, result, reason, decision_ts
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (100, "test-bot", "EUR/USD", "1min", "CALL", 1.1,
             None, "PENDING", "unit test", 95),
        )
        signal_id = cursor.lastrowid
        connection.execute(
            "UPDATE signals SET exit_price=?, result=? WHERE id=?",
            (1.101, "WIN", signal_id),
        )
        events = connection.execute(
            "SELECT event_type, signal_id FROM signal_events "
            "WHERE signal_id=? ORDER BY event_id",
            (signal_id,),
        ).fetchall()
        assert events == [
            ("SIGNAL_RECORDED", signal_id),
            ("SIGNAL_EVALUATED", signal_id),
        ]

        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE signal_events SET reason='tampered' WHERE signal_id=?",
                (signal_id,),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "DELETE FROM signal_events WHERE signal_id=?",
                (signal_id,),
            )

    with sqlite3.connect(str(database)) as connection:
        preserved = connection.execute(
            "SELECT event_type, result FROM signal_events "
            "WHERE signal_id=? ORDER BY event_id",
            (signal_id,),
        ).fetchall()
    assert preserved == [
        ("SIGNAL_RECORDED", "PENDING"),
        ("SIGNAL_EVALUATED", "WIN"),
    ]


@pytest.mark.parametrize("tracker_path", TRACKERS, ids=("gold", "forex"))
def test_tracker_database_file_is_private_on_posix(tracker_path, tmp_path, monkeypatch):
    import os
    import stat

    if os.name != "posix":
        pytest.skip("POSIX file mode semantics required")

    module_name = f"private_tracker_{tracker_path.parent.name}"
    spec = importlib.util.spec_from_file_location(module_name, tracker_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    database = tmp_path / tracker_path.parent.name / "private.sqlite3"
    monkeypatch.setattr(module, "DB_PATH", database)
    with module._connection():
        pass
    assert stat.S_IMODE(database.stat().st_mode) == 0o600
