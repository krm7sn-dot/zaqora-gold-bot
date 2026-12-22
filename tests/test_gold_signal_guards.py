"""Regression tests for Gold scanner persistence and direct Telegram guards."""
import asyncio
from types import SimpleNamespace

import pytest

from gold_bot import gold_bot


@pytest.fixture
def reset_last_alert(monkeypatch):
    monkeypatch.setitem(gold_bot.LAST_ALERT_SIG, "sig", "WAIT")
    monkeypatch.setitem(gold_bot.LAST_ALERT_SIG, "ts", 0.0)


def test_scanner_does_not_advance_last_alert_when_persistence_fails(monkeypatch, reset_last_alert, tmp_path):
    async def fail_persist(*args, **kwargs):
        raise gold_bot.SignalPersistenceError("not committed")

    monkeypatch.setattr(gold_bot, "persist_signal_deliveries_and_dispatch", fail_persist)
    monkeypatch.setattr(gold_bot, "DB_PATH", tmp_path / "signals.sqlite3")
    app = SimpleNamespace(bot=object())

    with pytest.raises(gold_bot.SignalPersistenceError):
        asyncio.run(gold_bot._persist_scanner_signal_and_mark(
            app, "CALL", "report", "alert", [], 123.0
        ))

    assert gold_bot.LAST_ALERT_SIG == {"sig": "WAIT", "ts": 0.0}


def test_scanner_advances_last_alert_only_after_persistence_succeeds(monkeypatch, reset_last_alert, tmp_path):
    events = []

    async def persist(*args, **kwargs):
        events.append("persisted")
        return {"claimed": 0, "delivered": 0, "retried": 0}

    monkeypatch.setattr(gold_bot, "persist_signal_deliveries_and_dispatch", persist)
    monkeypatch.setattr(gold_bot, "DB_PATH", tmp_path / "signals.sqlite3")
    app = SimpleNamespace(bot=object())

    asyncio.run(gold_bot._persist_scanner_signal_and_mark(
        app, "PUT", "report", "alert", [], 456.0
    ))

    assert events == ["persisted"]
    assert gold_bot.LAST_ALERT_SIG == {"sig": "PUT", "ts": 456.0}


def test_scanner_retries_same_signal_after_failed_persistence(monkeypatch, reset_last_alert, tmp_path):
    attempts = []

    async def persist(*args, **kwargs):
        attempts.append(len(attempts) + 1)
        if len(attempts) == 1:
            raise gold_bot.SignalPersistenceError("not committed")
        return {"claimed": 0, "delivered": 0, "retried": 0}

    monkeypatch.setattr(gold_bot, "persist_signal_deliveries_and_dispatch", persist)
    monkeypatch.setattr(gold_bot, "DB_PATH", tmp_path / "signals.sqlite3")
    app = SimpleNamespace(bot=object())

    with pytest.raises(gold_bot.SignalPersistenceError):
        asyncio.run(gold_bot._persist_scanner_signal_and_mark(
            app, "CALL", "report", "alert", [], 10.0
        ))
    assert gold_bot.LAST_ALERT_SIG == {"sig": "WAIT", "ts": 0.0}

    asyncio.run(gold_bot._persist_scanner_signal_and_mark(
        app, "CALL", "report", "alert", [], 20.0
    ))

    assert attempts == [1, 2]
    assert gold_bot.LAST_ALERT_SIG == {"sig": "CALL", "ts": 20.0}


@pytest.mark.parametrize("direction", ["CALL", "PUT", "call", "put"])
def test_direct_signal_helper_rejects_directional_messages_before_telegram(direction, monkeypatch):
    sent = []

    class FakeBot:
        async def send_message(self, **kwargs):
            sent.append("message")

        async def send_photo(self, **kwargs):
            sent.append("photo")

        async def send_sticker(self, **kwargs):
            sent.append("sticker")

    monkeypatch.setattr(gold_bot, "_admin_commands_only", lambda: False)

    with pytest.raises(ValueError, match="durable Telegram outbox"):
        asyncio.run(gold_bot.send_signal_with_sticker(
            FakeBot(), 123, direction, "directional signal"
        ))

    assert sent == []
