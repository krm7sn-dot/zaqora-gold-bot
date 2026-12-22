import asyncio
import importlib
import sqlite3

import pytest

from unified_bot.health import build_health_snapshot, format_health_report


def test_health_snapshot_reports_aggregate_outbox_state_without_payloads(tmp_path):
    db = tmp_path / "signals.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            """CREATE TABLE delivery_outbox (
                id INTEGER PRIMARY KEY,
                idempotency_key TEXT,
                payload_json TEXT,
                state TEXT,
                created_at INTEGER
            )"""
        )
        conn.executemany(
            "INSERT INTO delivery_outbox VALUES (?, ?, ?, ?, ?)",
            [
                (1, "secret-chat-key", '{"chat_id":987654,"text":"private"}', "pending", 900),
                (2, "another-key", '{"chat_id":123456}', "inflight", 950),
                (3, "done-key", "{}", "delivered", 800),
                (4, "dead-key", "{}", "dead", 700),
            ],
        )

    snapshot = build_health_snapshot(
        db, mode="live", worker_status="running", now=1000
    )

    assert snapshot == {
        "mode": "live",
        "database": "ok",
        "outbox": "ok",
        "pending": 1,
        "inflight": 1,
        "delivered": 1,
        "dead": 1,
        "oldest_queued_age_seconds": 100,
        "worker": "running",
        "risk_config": "unknown",
        "risk_reason": "",
    }
    report = format_health_report("Zaqora FX", snapshot)
    assert "987654" not in report
    assert "123456" not in report
    assert "private" not in report
    assert "secret-chat-key" not in report


def test_health_snapshot_handles_uninitialized_outbox(tmp_path):
    db = tmp_path / "signals.sqlite3"
    with sqlite3.connect(db):
        pass

    snapshot = build_health_snapshot(
        db, mode="dry_run", worker_status="not_started", now=1000
    )

    assert snapshot["database"] == "ok"
    assert snapshot["outbox"] == "not_initialized"
    assert snapshot["pending"] == 0
    assert snapshot["worker"] == "not_started"
    assert snapshot["risk_config"] == "unknown"


def test_health_snapshot_hides_database_error_details(tmp_path):
    db = tmp_path / "invalid.sqlite3"
    db.write_text("not a sqlite database", encoding="utf-8")

    snapshot = build_health_snapshot(
        db, mode="unknown", worker_status="unknown", now=1000
    )

    assert snapshot["database"] == "error"
    assert snapshot["outbox"] == "not_initialized"
    report = format_health_report("Zaqora Gold", snapshot)
    assert str(tmp_path) not in report
    assert "invalid.sqlite3" not in report


@pytest.mark.parametrize(
    "module_name",
    ["gold_bot.gold_bot", "qawi_bot.signal_bot"],
)
def test_health_command_is_admin_only(monkeypatch, module_name):
    module = importlib.import_module(module_name)
    sent = []

    class Message:
        async def reply_text(self, text):
            sent.append(text)

    class Update:
        message = Message()

    monkeypatch.setattr(module, "is_admin", lambda update: False)
    asyncio.run(module.health_cmd(Update(), None))
    assert len(sent) == 1
    assert "⛔" in sent[0]


def test_health_report_explains_invalid_risk_configuration_without_raw_details(tmp_path):
    db = tmp_path / "signals.sqlite3"
    with sqlite3.connect(db):
        pass

    snapshot = build_health_snapshot(
        db,
        mode="live",
        worker_status="running",
        risk_status="invalid",
        risk_reason="missing/invalid costs for XAU/USD\n",
        now=1000,
    )
    report = format_health_report("Zaqora Gold", snapshot)

    assert "غير صالح" in report
    assert "سبب الحظر: missing/invalid costs for XAU/USD" in report
    assert "\n" not in snapshot["risk_reason"]
