import asyncio
import importlib
import sqlite3

import pytest

from gold_bot.health import build_health_snapshot, format_health_report


def _create_outbox_database(path):
    with sqlite3.connect(path) as conn:
        conn.execute(
            """CREATE TABLE delivery_outbox (
                id INTEGER PRIMARY KEY,
                idempotency_key TEXT,
                payload_json TEXT,
                state TEXT,
                created_at INTEGER
            )"""
        )


def test_gold_health_reports_aggregate_outbox_without_private_payloads(tmp_path):
    db = tmp_path / "gold_signals.sqlite3"
    _create_outbox_database(db)

    with sqlite3.connect(db) as conn:
        conn.executemany(
            "INSERT INTO delivery_outbox VALUES (?, ?, ?, ?, ?)",
            [
                (1, "private-key-one",
                 '{"chat_id":987654,"text":"private message"}',
                 "pending", 900),
                (2, "private-key-two",
                 '{"chat_id":123456}',
                 "inflight", 950),
                (3, "completed-key", "{}", "delivered", 800),
                (4, "dead-key", "{}", "dead", 700),
            ],
        )

    snapshot = build_health_snapshot(
        db,
        mode="live",
        worker_status="running",
        now=1000,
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

    report = format_health_report("Zaqora Gold", snapshot)

    assert "Zaqora Gold" in report
    assert "987654" not in report
    assert "123456" not in report
    assert "private message" not in report
    assert "private-key-one" not in report
    assert "private-key-two" not in report


def test_gold_health_handles_uninitialized_outbox(tmp_path):
    db = tmp_path / "empty_gold.sqlite3"

    with sqlite3.connect(db):
        pass

    snapshot = build_health_snapshot(
        db,
        mode="dry_run",
        worker_status="not_started",
        now=1000,
    )

    assert snapshot["database"] == "ok"
    assert snapshot["outbox"] == "not_initialized"
    assert snapshot["pending"] == 0
    assert snapshot["worker"] == "not_started"
    assert snapshot["risk_config"] == "unknown"


def test_gold_health_hides_database_error_details(tmp_path):
    db = tmp_path / "invalid_gold.sqlite3"
    db.write_text("not a sqlite database", encoding="utf-8")

    snapshot = build_health_snapshot(
        db,
        mode="unknown",
        worker_status="unknown",
        now=1000,
    )

    assert snapshot["database"] == "error"
    assert snapshot["outbox"] == "not_initialized"

    report = format_health_report("Zaqora Gold", snapshot)

    assert "Zaqora Gold" in report
    assert str(tmp_path) not in report
    assert "invalid_gold.sqlite3" not in report


def test_gold_health_sanitizes_invalid_risk_reason(tmp_path):
    db = tmp_path / "gold_risk.sqlite3"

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

    assert snapshot["risk_config"] == "invalid"
    assert snapshot["risk_reason"] == "missing/invalid costs for XAU/USD"
    assert "\u063a\u064a\u0631 \u0635\u0627\u0644\u062d" in report
    assert "\u0633\u0628\u0628 \u0627\u0644\u062d\u0638\u0631: missing/invalid costs for XAU/USD" in report


def test_gold_health_normalizes_unrecognized_status_values(tmp_path):
    db = tmp_path / "gold_unknown.sqlite3"

    snapshot = build_health_snapshot(
        db,
        mode="unexpected-mode",
        worker_status="unexpected-worker",
        risk_status="unexpected-risk",
        risk_reason="must not appear",
        now=1000,
    )

    assert snapshot["mode"] == "unknown"
    assert snapshot["database"] == "ok"
    assert snapshot["worker"] == "unknown"
    assert snapshot["risk_config"] == "unknown"
    assert snapshot["risk_reason"] == ""


def test_gold_health_command_rejects_non_admin_before_health_check(monkeypatch):
    module = importlib.import_module("gold_bot.gold_bot")
    sent = []

    class Message:
        async def reply_text(self, text):
            sent.append(text)

    class Update:
        def __init__(self):
            self.message = Message()

    monkeypatch.setattr(module, "is_admin", lambda _update: False)

    def forbidden_health_check(*args, **kwargs):
        pytest.fail("Health snapshot must not run for a non-admin user.")

    monkeypatch.setattr(
        module,
        "build_health_snapshot",
        forbidden_health_check,
    )

    asyncio.run(module.health_cmd(Update(), None))

    assert len(sent) == 1
    assert sent[0] == "\u26d4 \u0647\u0630\u0627 \u0627\u0644\u0623\u0645\u0631 \u0645\u062a\u0627\u062d \u0644\u0644\u0645\u0633\u0624\u0648\u0644 \u0627\u0644\u0645\u0639\u062a\u0645\u062f \u0641\u0642\u0637."



def test_gold_health_reports_signals_only_decision_and_execution_status(tmp_path):
    db = tmp_path / "signals_only.sqlite3"
    _create_outbox_database(db)
    snapshot = build_health_snapshot(
        db,
        mode="live",
        worker_status="running",
        risk_status="valid",
        signals_only=True,
        signal_decision="PUT",
        commission_status="INCOMPLETE",
        now=1000,
    )
    report = format_health_report("Zaqora Gold", snapshot)

    assert snapshot["signal_decision"] == "PUT"
    assert snapshot["execution_eligibility"] == "NOT_APPLICABLE"
    assert snapshot["commission_status"] == "NOT_REQUIRED"
    assert "Mode: SIGNALS ONLY" in report
    assert "Execution eligibility: NOT_APPLICABLE" in report
    assert "Commission status: NOT_REQUIRED" in report
    assert "Signal performance basis: gross price movement only; no spread/commission deducted." in report
