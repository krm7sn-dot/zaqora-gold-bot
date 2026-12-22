"""Regression tests for Gold scalp session guards."""
import asyncio
import datetime as dt
import time
from types import SimpleNamespace

import pytest

from gold_bot import gold_bot
from gold_bot.market_session import (
    is_rollover_window,
    is_weekend_market_closure,
)


UTC = dt.timezone.utc


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (dt.datetime(2026, 1, 5, 21, 44, 59, tzinfo=UTC), False),
        (dt.datetime(2026, 1, 5, 21, 45, 0, tzinfo=UTC), True),
        (dt.datetime(2026, 1, 5, 22, 0, 0, tzinfo=UTC), True),
        (dt.datetime(2026, 1, 5, 22, 30, 0, tzinfo=UTC), True),
        (dt.datetime(2026, 1, 5, 22, 30, 1, tzinfo=UTC), False),
    ],
)
def test_scalp_rollover_boundaries(now, expected):
    assert is_rollover_window(now) is expected


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (dt.datetime(2026, 1, 9, 19, 59, 59, tzinfo=UTC), False),
        (dt.datetime(2026, 1, 9, 20, 0, 0, tzinfo=UTC), True),
        (dt.datetime(2026, 1, 11, 22, 0, 0, tzinfo=UTC), True),
        (dt.datetime(2026, 1, 11, 22, 59, 59, tzinfo=UTC), True),
        (dt.datetime(2026, 1, 11, 23, 0, 0, tzinfo=UTC), False),
        (dt.datetime(2026, 1, 12, 0, 0, 0, tzinfo=UTC), False),
    ],
)
def test_scalp_weekend_contract_boundaries(now, expected):
    assert is_weekend_market_closure(now) is expected


def test_current_weekend_contract_does_not_block_saturday():
    now = dt.datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
    assert is_weekend_market_closure(now) is False


def test_scalp_guard_does_not_block_outside_weekend_or_rollover():
    now = dt.datetime(2026, 1, 8, 12, 0, tzinfo=UTC)
    assert gold_bot._gold_scalp_session_block_reason(now) is None


def test_scalp_guard_blocks_before_market_data_or_analyzer(monkeypatch):
    monkeypatch.setattr(gold_bot, "_admin_commands_only", lambda: False)
    monkeypatch.setattr(gold_bot, "is_rollover_window", lambda now: True)
    monkeypatch.setattr(gold_bot, "is_weekend_market_closure", lambda now: False)

    # A cached directional result must not bypass the scalp session guard.
    monkeypatch.setitem(
        gold_bot._CACHE,
        "scalp",
        (time.monotonic(), "CALL", "cached directional result"),
    )

    def forbidden(*args, **kwargs):
        pytest.fail("market data or analyzer must not be reached")

    monkeypatch.setattr(gold_bot, "fetch_gold_candles", forbidden)
    monkeypatch.setattr(gold_bot, "get_htf_gold", forbidden)
    monkeypatch.setattr(gold_bot, "MegaMarketAnalyzer", forbidden)

    signal, report = gold_bot.analyze_gold("scalp")

    assert signal == "WAIT"
    assert "Rollover" in report


def test_weekend_scalp_guard_blocks_before_market_data_or_analyzer(monkeypatch):
    monkeypatch.setattr(gold_bot, "_admin_commands_only", lambda: False)
    monkeypatch.setattr(gold_bot, "is_rollover_window", lambda now: False)
    monkeypatch.setattr(gold_bot, "is_weekend_market_closure", lambda now: True)

    # A cached directional result must not bypass the weekend session guard.
    monkeypatch.setitem(
        gold_bot._CACHE,
        "scalp",
        (time.monotonic(), "PUT", "cached directional result"),
    )

    def forbidden(*args, **kwargs):
        pytest.fail("market data or analyzer must not be reached")

    monkeypatch.setattr(gold_bot, "fetch_gold_candles", forbidden)
    monkeypatch.setattr(gold_bot, "get_htf_gold", forbidden)
    monkeypatch.setattr(gold_bot, "MegaMarketAnalyzer", forbidden)

    signal, report = gold_bot.analyze_gold("scalp")

    assert signal == "WAIT"
    assert "إغلاق السوق الأسبوعي" in report


def test_blocked_scalp_has_no_directional_side_effects(monkeypatch):
    original_last_alert = dict(gold_bot.LAST_ALERT_SIG)
    original_cache = dict(gold_bot._CACHE)
    events = []

    class FakeMessage:
        chat_id = 123

        async def reply_text(self, *args, **kwargs):
            events.append(("reply", args))

    class FakeQuery:
        data = "gold_scalp"
        message = FakeMessage()

        async def answer(self, *args, **kwargs):
            events.append(("query_answer", args))

    class FakeBot:
        pass

    query = FakeQuery()
    update = SimpleNamespace(
        callback_query=query,
        effective_user=SimpleNamespace(id=1),
    )
    context = SimpleNamespace(bot=FakeBot())

    def forbidden(*args, **kwargs):
        events.append(("forbidden_call", args))
        raise AssertionError("blocked scalp must not reach this operation")

    async def capture_signal(bot, chat_id, signal, report):
        events.append(("telegram_signal", signal, report))

    try:
        gold_bot.LAST_ALERT_SIG.clear()
        gold_bot.LAST_ALERT_SIG.update({"sig": "WAIT", "ts": 0.0})

        monkeypatch.setattr(gold_bot, "is_admin", lambda update: True)
        monkeypatch.setattr(gold_bot, "_admin_commands_only", lambda: False)
        monkeypatch.setattr(gold_bot, "_telegram_polling_only", lambda: False)
        monkeypatch.setattr(
            gold_bot.SafetyGate, "require_telegram_send", lambda: None
        )
        monkeypatch.setattr(
            gold_bot, "check_gold_news_status",
            lambda *args: {"danger": False, "available": True},
        )
        monkeypatch.setattr(gold_bot, "is_rollover_window", lambda now: True)
        monkeypatch.setattr(gold_bot, "is_weekend_market_closure", lambda now: False)

        monkeypatch.setattr(gold_bot, "fetch_gold_candles", forbidden)
        monkeypatch.setattr(gold_bot, "get_htf_gold", forbidden)
        monkeypatch.setattr(gold_bot, "MegaMarketAnalyzer", forbidden)
        monkeypatch.setattr(gold_bot, "persist_signal_and_dispatch", forbidden)
        monkeypatch.setattr(gold_bot, "send_signal_with_sticker", capture_signal)

        asyncio.run(gold_bot.on_button(update, context))

        assert not any(event[0] == "forbidden_call" for event in events)
        assert any(
            event[0] == "telegram_signal" and event[1] == "WAIT"
            for event in events
        )
        assert not any(
            event[0] == "telegram_signal" and event[1] in ("CALL", "PUT")
            for event in events
        )
        assert gold_bot.LAST_ALERT_SIG == {"sig": "WAIT", "ts": 0.0}

    finally:
        gold_bot.LAST_ALERT_SIG.clear()
        gold_bot.LAST_ALERT_SIG.update(original_last_alert)
        gold_bot._CACHE.clear()
        gold_bot._CACHE.update(original_cache)
