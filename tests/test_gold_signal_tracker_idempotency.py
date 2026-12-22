from __future__ import annotations

import sqlite3

import pytest

from gold_bot import outbox, signal_tracker


def test_gold_signal_duplicate_reuses_signal_and_outbox_rows(
    monkeypatch, tmp_path
):
    fixed_now = 1_800_000_000
    monkeypatch.setattr(signal_tracker.time, "time", lambda: fixed_now)

    db_path = tmp_path / "gold-signals.sqlite3"
    monkeypatch.setattr(signal_tracker, "DB_PATH", db_path)
    monkeypatch.setattr(
        signal_tracker, "_fetch_td_live_price", lambda _symbol: 2345.50
    )
    monkeypatch.setattr(
        signal_tracker, "_schedule_evaluation", lambda *args: True
    )

    bot = "Zaqora Gold"
    symbol = "XAU/USD"
    timeframe = "5m"
    direction = "CALL"
    delivery_key = "telegram:123"

    payload = {
        "messages": [
            {
                "kind": "text",
                "chat_id": 123,
                "text": "Gold CALL signal",
            }
        ]
    }
    record_args = (bot, symbol, timeframe, direction)

    assert signal_tracker.record_signal(
        *record_args,
        reason="Regression test",
        signal_ts=fixed_now,
        outbox_items=[(delivery_key, payload)],
    ) is True

    with sqlite3.connect(db_path) as conn:
        first_signal_rows = conn.execute(
            """
            SELECT id FROM signals
            WHERE bot=? AND symbol=? AND tf=? AND direction=?
            """,
            (bot, symbol, timeframe, direction),
        ).fetchall()
        first_outbox_rows = conn.execute(
            """
            SELECT id, idempotency_key, payload_json
            FROM delivery_outbox
            """
        ).fetchall()

    assert len(first_signal_rows) == 1
    assert len(first_outbox_rows) == 1

    first_signal_id = first_signal_rows[0][0]
    first_outbox_id, first_key, first_payload = first_outbox_rows[0]
    assert first_key == f"signal:{first_signal_id}:{delivery_key}"

    assert signal_tracker.record_signal(
        *record_args,
        reason="Regression test retry",
        signal_ts=fixed_now,
        outbox_items=[(delivery_key, payload)],
    ) is True

    with sqlite3.connect(db_path) as conn:
        duplicate_signal_rows = conn.execute(
            """
            SELECT id FROM signals
            WHERE bot=? AND symbol=? AND tf=? AND direction=?
            """,
            (bot, symbol, timeframe, direction),
        ).fetchall()
        duplicate_outbox_rows = conn.execute(
            """
            SELECT id, idempotency_key, payload_json
            FROM delivery_outbox
            """
        ).fetchall()

    assert len(duplicate_signal_rows) == 1
    assert duplicate_signal_rows[0][0] == first_signal_id
    assert len(duplicate_outbox_rows) == 1
    assert duplicate_outbox_rows[0] == (
        first_outbox_id,
        first_key,
        first_payload,
    )

    different_payload = {
        "messages": [
            {
                "kind": "text",
                "chat_id": 123,
                "text": "Different Gold CALL payload",
            }
        ]
    }
    with pytest.raises(outbox.OutboxError):
        signal_tracker.record_signal(
            *record_args,
            reason="Regression test changed payload",
            signal_ts=fixed_now,
            outbox_items=[(delivery_key, different_payload)],
        )

    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0] == 1
        assert (
            conn.execute("SELECT COUNT(*) FROM delivery_outbox").fetchone()[0]
            == 1
        )
        final_outbox_row = conn.execute(
            """
            SELECT id, idempotency_key, payload_json
            FROM delivery_outbox
            """
        ).fetchone()

    assert final_outbox_row == (first_outbox_id, first_key, first_payload)
