"""Atomic Gold signal and delivery-outbox persistence regression tests."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def _load_gold_tracker(database: Path, monkeypatch):
    path = ROOT / "gold_bot" / "signal_tracker.py"
    spec = importlib.util.spec_from_file_location("atomic_outbox_gold_tracker", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "DB_PATH", database)
    monkeypatch.setattr(module, "_fetch_td_live_price", lambda symbol: 2000.0)
    monkeypatch.setattr(module, "_schedule_evaluation", lambda *args: None)
    monkeypatch.setattr(module.time, "time", lambda: 1_700_000_000)
    return module


def test_gold_signal_and_delivery_intent_commit_atomically(tmp_path, monkeypatch):
    database = tmp_path / "gold" / "signals.sqlite3"
    tracker = _load_gold_tracker(database, monkeypatch)

    assert tracker.record_signal(
        "test-bot", "XAU/USD", "5m", "CALL", "test",
        outbox_items=[
            ("chat-123", {"chat_id": 123, "text": "CALL XAU/USD"}),
        ],
    )

    with sqlite3.connect(database) as conn:
        signals = conn.execute("SELECT id, symbol FROM signals").fetchall()
        deliveries = conn.execute(
            "SELECT idempotency_key, payload_json, state FROM delivery_outbox"
        ).fetchall()

    assert len(signals) == 1
    assert len(deliveries) == 1
    assert deliveries[0][0] == f"signal:{signals[0][0]}:chat-123"
    assert '"chat_id":123' in deliveries[0][1]
    assert deliveries[0][2] == "pending"


def test_gold_invalid_delivery_payload_rolls_back_signal(tmp_path, monkeypatch):
    database = tmp_path / "gold" / "signals.sqlite3"
    tracker = _load_gold_tracker(database, monkeypatch)

    with pytest.raises(ValueError, match="JSON serializable"):
        tracker.record_signal(
            "test-bot", "XAU/USD", "5m", "PUT", "test",
            outbox_items=[("chat-123", {"chat_id": 123, "unsafe": object()})],
        )

    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM delivery_outbox").fetchone()[0] == 0
