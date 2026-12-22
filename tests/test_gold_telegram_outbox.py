from __future__ import annotations

import asyncio

import pytest

from gold_bot import telegram_outbox


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, **kwargs):
        self.sent.append(("text", kwargs))

    async def send_sticker(self, **kwargs):
        self.sent.append(("sticker", kwargs))

    async def send_photo(self, **kwargs):
        self.sent.append(("photo", kwargs))


def test_telegram_message_is_json_safe_and_requires_one_content():
    payload = telegram_outbox.telegram_message(
        123, text="CALL signal"
    )
    assert payload == {
        "chat_id": 123,
        "kind": "text",
        "text": "CALL signal",
    }
    with pytest.raises(ValueError):
        telegram_outbox.telegram_message(123, text="x", sticker="file-id")


def test_dispatch_telegram_outbox_sends_ordered_messages(monkeypatch, tmp_path):
    bot = FakeBot()
    captured = {}

    async def fake_dispatch(db_path, sender, *, limit):
        captured["db_path"] = db_path
        captured["limit"] = limit
        await sender({
            "messages": [
                {"kind": "sticker", "chat_id": 123, "file_id": "sticker-id"},
                {"kind": "text", "chat_id": 123, "text": "CALL signal"},
            ]
        })
        return {"claimed": 1, "delivered": 1, "retried": 0}

    monkeypatch.setattr(telegram_outbox, "dispatch_pending", fake_dispatch)
    monkeypatch.setattr(
        telegram_outbox.SafetyGate, "require_telegram_send", lambda: None
    )

    result = asyncio.run(telegram_outbox.dispatch_telegram_outbox(
        str(tmp_path / "signals.db"), bot, limit=5
    ))

    assert result == {"claimed": 1, "delivered": 1, "retried": 0}
    assert captured["limit"] == 5
    assert [item[0] for item in bot.sent] == ["sticker", "text"]
    assert bot.sent[0][1]["sticker"] == "sticker-id"


def test_persist_signal_enqueues_before_dispatch(monkeypatch, tmp_path):
    calls = {}
    bot = FakeBot()

    def recorder(*args, outbox_items=None):
        calls["args"] = args
        calls["items"] = outbox_items
        return True

    async def fake_dispatch(db_path, active_bot, *, limit=20):
        calls["dispatch"] = (db_path, active_bot)
        return {"claimed": 1, "delivered": 1, "retried": 0}

    monkeypatch.setattr(
        telegram_outbox, "dispatch_telegram_outbox", fake_dispatch
    )
    message = telegram_outbox.telegram_message(123, text="persisted")
    result = asyncio.run(telegram_outbox.persist_signal_and_dispatch(
        recorder,
        str(tmp_path / "signals.db"),
        bot,
        delivery_key="chat:123",
        messages=[message],
        record_args=("Gold", "XAU/USD", "5m", "CALL", "reason", 100),
    ))

    assert result["delivered"] == 1
    assert calls["args"] == ("Gold", "XAU/USD", "5m", "CALL", "reason", 100)
    assert calls["items"][0][0] == "chat:123"
    assert calls["items"][0][1]["messages"] == [message]
    assert calls["dispatch"] == (str(tmp_path / "signals.db"), bot)


def test_persistence_failure_never_dispatches(monkeypatch, tmp_path):
    dispatched = False

    def recorder(*args, outbox_items=None):
        return False

    async def fake_dispatch(*args, **kwargs):
        nonlocal dispatched
        dispatched = True
        return {}

    monkeypatch.setattr(
        telegram_outbox, "dispatch_telegram_outbox", fake_dispatch
    )
    async def run():
        with pytest.raises(telegram_outbox.SignalPersistenceError):
            await telegram_outbox.persist_signal_and_dispatch(
                recorder,
                str(tmp_path / "signals.db"),
                FakeBot(),
                delivery_key="chat:123",
                messages=[telegram_outbox.telegram_message(123, text="blocked")],
                record_args=("Gold", "XAU/USD", "5m", "CALL"),
            )
    asyncio.run(run())
    assert dispatched is False


def test_outbox_worker_recovers_until_lifecycle_stop(monkeypatch):
    calls = []
    stop_event = asyncio.Event()

    async def fake_dispatch(db_path, bot, *, limit=20):
        calls.append((db_path, bot, limit))
        stop_event.set()
        return {"claimed": 1, "delivered": 1, "retried": 0}

    monkeypatch.setattr(telegram_outbox, "dispatch_telegram_outbox", fake_dispatch)
    bot = FakeBot()
    asyncio.run(telegram_outbox.run_outbox_worker(
        "signals.sqlite3", bot, interval_seconds=0.01, stop_event=stop_event
    ))

    assert calls == [("signals.sqlite3", bot, 20)]


def test_outbox_worker_rejects_nonpositive_interval():
    with pytest.raises(ValueError, match="positive"):
        asyncio.run(telegram_outbox.run_outbox_worker(
            "signals.sqlite3", FakeBot(), interval_seconds=0
        ))


@pytest.mark.parametrize("kind", ["sticker", "photo"])
def test_failed_media_delivery_is_retried_not_marked_delivered(
    monkeypatch, tmp_path, kind
):
    import sqlite3
    from gold_bot.outbox import enqueue

    class FailingMediaBot(FakeBot):
        async def send_sticker(self, **kwargs):
            raise RuntimeError("Telegram unavailable")

        async def send_photo(self, **kwargs):
            raise RuntimeError("Telegram unavailable")

    monkeypatch.setattr(
        telegram_outbox.SafetyGate, "require_telegram_send", lambda: None
    )
    db = tmp_path / "outbox.sqlite3"
    enqueue(db, "media:1", {
        "messages": [{
            "kind": kind,
            "chat_id": 123,
            "file_id": "media-id",
        }]
    })

    result = asyncio.run(
        telegram_outbox.dispatch_telegram_outbox(str(db), FailingMediaBot())
    )

    assert result == {"claimed": 1, "delivered": 0, "retried": 1}
    with sqlite3.connect(db) as conn:
        state, attempts, last_error = conn.execute(
            "SELECT state, attempts, last_error FROM delivery_outbox"
        ).fetchone()
    assert state == "pending"
    assert attempts == 1
    assert last_error == "RuntimeError"


def test_optional_media_failure_does_not_block_durable_signal_text(
    monkeypatch, tmp_path
):
    import sqlite3
    from gold_bot.outbox import enqueue

    class StickerFailureBot(FakeBot):
        async def send_sticker(self, **kwargs):
            raise RuntimeError("Telegram media unavailable")

    monkeypatch.setattr(
        telegram_outbox.SafetyGate, "require_telegram_send", lambda: None
    )
    db = tmp_path / "outbox.sqlite3"
    enqueue(db, "signal-with-optional-media", {
        "messages": [
            {"kind": "sticker", "chat_id": 123, "file_id": "sticker-id"},
            {"kind": "text", "chat_id": 123, "text": "CALL signal"},
        ]
    })

    result = asyncio.run(
        telegram_outbox.dispatch_telegram_outbox(str(db), StickerFailureBot())
    )

    assert result == {"claimed": 1, "delivered": 1, "retried": 0}
    with sqlite3.connect(db) as conn:
        state = conn.execute(
            "SELECT state FROM delivery_outbox"
        ).fetchone()[0]
    assert state == "delivered"



def test_gold_telegram_adapter_uses_same_persistence_exception():
    from gold_bot.persistence import SignalPersistenceError

    assert telegram_outbox.SignalPersistenceError is SignalPersistenceError
