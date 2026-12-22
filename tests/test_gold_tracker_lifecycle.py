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


def test_import_does_not_open_database_start_threads_or_call_network():
    tracker_path = ROOT / "gold_bot" / "signal_tracker.py"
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


def test_tracker_resume_occurs_only_after_explicit_start_and_shutdown_is_idempotent():
    tracker_path = ROOT / "gold_bot" / "signal_tracker.py"
    module_name = f"lifecycle_tracker_{tracker_path.parent.name}"
    spec = importlib.util.spec_from_file_location(module_name, tracker_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    with patch.object(module, "resume_pending_signals", return_value=3) as resume:
        assert module.start_tracker() == 3
        resume.assert_called_once_with()

    module.shutdown_tracker()
    module.shutdown_tracker()



def test_restart_waits_until_previous_executor_has_stopped():
    tracker_path = ROOT / "gold_bot" / "signal_tracker.py"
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



def test_nonblocking_shutdown_keeps_restart_waiting_for_old_workers():
    tracker_path = ROOT / "gold_bot" / "signal_tracker.py"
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


def test_tracker_connection_context_always_closes_sqlite_connection():
    tracker_path = ROOT / "gold_bot" / "signal_tracker.py"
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


def test_tracker_init_creates_database_parent_and_releases_file(tmp_path, monkeypatch):
    tracker_path = ROOT / "gold_bot" / "signal_tracker.py"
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


def test_stats_snapshot_releases_database_connection(tmp_path, monkeypatch):
    tracker_path = ROOT / "gold_bot" / "signal_tracker.py"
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


def test_signal_event_ledger_is_append_only_and_captures_evaluation(
    tmp_path, monkeypatch
):
    tracker_path = ROOT / "gold_bot" / "signal_tracker.py"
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
            (100, "test-bot", "XAU/USD", "1min", "CALL", 1.1,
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


def test_tracker_database_file_is_private_on_posix(tmp_path, monkeypatch):
    tracker_path = ROOT / "gold_bot" / "signal_tracker.py"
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


def test_init_db_snapshots_only_signals_without_existing_events(tmp_path, monkeypatch):
    from gold_bot import signal_tracker

    database = tmp_path / "legacy-events.sqlite3"
    monkeypatch.setattr(signal_tracker, "DB_PATH", database)

    # Simulate a database created before the event ledger existed.
    with sqlite3.connect(database) as conn:
        conn.execute(
            """CREATE TABLE signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER, bot TEXT, symbol TEXT, tf TEXT,
                direction TEXT, entry_price REAL, exit_price REAL,
                result TEXT, reason TEXT, decision_ts INTEGER
            )"""
        )
        cursor = conn.execute(
            """INSERT INTO signals(
                ts, bot, symbol, tf, direction, entry_price,
                exit_price, result, reason, decision_ts
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (100, "gold-test", "XAU/USD", "5m", "CALL",
             2000.0, None, "PENDING", "legacy", 99),
        )
        legacy_id = cursor.lastrowid

    signal_tracker.init_db()

    with sqlite3.connect(database) as conn:
        cursor = conn.execute(
            """INSERT INTO signals(
                ts, bot, symbol, tf, direction, entry_price,
                exit_price, result, reason, decision_ts
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (200, "gold-test", "XAU/USD", "5m", "PUT",
             2001.0, None, "PENDING", "modern", 199),
        )
        modern_id = cursor.lastrowid

    signal_tracker.init_db()
    signal_tracker.init_db()

    with sqlite3.connect(database) as conn:
        legacy_events = conn.execute(
            "SELECT event_type FROM signal_events WHERE signal_id=? ORDER BY event_id",
            (legacy_id,),
        ).fetchall()
        modern_events = conn.execute(
            "SELECT event_type FROM signal_events WHERE signal_id=? ORDER BY event_id",
            (modern_id,),
        ).fetchall()

    assert legacy_events == [("LEGACY_SNAPSHOT",)]
    assert modern_events == [("SIGNAL_RECORDED",)]


def test_evaluate_after_expiry_characterizes_safety_gate_blocked_as_three_attempts_then_no_data(
    tmp_path, monkeypatch
):
    from unittest.mock import Mock

    from gold_bot import signal_tracker
    from gold_bot.safety import SafetyGateBlocked

    database = tmp_path / "safety-evaluation.sqlite3"
    monkeypatch.setattr(signal_tracker, "DB_PATH", database)
    signal_tracker.init_db()

    now = int(signal_tracker.time.time())
    with sqlite3.connect(database) as conn:
        cursor = conn.execute(
            """INSERT INTO signals(
                ts, bot, symbol, tf, direction, entry_price,
                exit_price, result, reason, decision_ts
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (now - 500, "gold-test", "XAU/USD", "5m", "CALL",
             2000.0, None, "PENDING", "characterisation", now - 501),
        )
        signal_id = cursor.lastrowid

    class ImmediateWait:
        def wait(self, timeout):
            return False

    monkeypatch.setattr(signal_tracker, "_tracker_shutdown_event", ImmediateWait())
    blocked_fetch = Mock(
        side_effect=SafetyGateBlocked("characterisation only")
    )
    monkeypatch.setattr(signal_tracker, "_fetch_td_expiry_close", blocked_fetch)
    request_json = Mock(side_effect=AssertionError("network call is forbidden"))
    monkeypatch.setattr(signal_tracker, "request_json", request_json)

    signal_tracker._evaluate_after_expiry(
        signal_id, "XAU/USD", "5m", "CALL", 2000.0, now - 100
    )

    assert blocked_fetch.call_count == 3
    assert request_json.call_count == 0

    with sqlite3.connect(database) as conn:
        row = conn.execute(
            "SELECT exit_price, result FROM signals WHERE id=?", (signal_id,)
        ).fetchone()

    assert row == (None, "NO_DATA")
