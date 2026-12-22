"""Regression tests for Signals-Only separation and fail-closed execution."""

import asyncio
from datetime import datetime as DateTime, timezone
from types import SimpleNamespace

import pytest

from gold_bot.config import engine_environment_scope
from gold_bot.safety import ExecutionBlocked, require_execution_allowed


@pytest.mark.parametrize(
    "action",
    [
        "create_order", "modify_order", "close_order",
        "open_position", "modify_position", "close_position",
        "execution_adapter",
    ],
)
def test_execution_gate_blocks_every_operation_in_signals_only(action):
    with engine_environment_scope({
        "GOLD_SIGNALS_ONLY": "1",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        with pytest.raises(ExecutionBlocked):
            require_execution_allowed(action)


@pytest.mark.parametrize(
    "action",
    [
        "create_order", "modify_order", "close_order",
        "open_position", "modify_position", "close_position",
        "execution_adapter",
    ],
)
def test_execution_gate_does_not_add_execution_capability_in_legacy_mode(action):
    with engine_environment_scope({
        "GOLD_SIGNALS_ONLY": "0",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        with pytest.raises(ExecutionBlocked):
            require_execution_allowed(action)


def test_signals_only_rejects_invalid_mode_value_fail_closed():
    with engine_environment_scope({
        "GOLD_SIGNALS_ONLY": "sometimes",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        with pytest.raises(ValueError, match="GOLD_SIGNALS_ONLY"):
            require_execution_allowed("create_order")


def test_signals_only_outbox_delivery_is_idempotent_and_has_no_execution_side_effect(
    monkeypatch, tmp_path
):
    from gold_bot.outbox import enqueue
    from gold_bot.telegram_outbox import dispatch_telegram_outbox

    class FakeBot:
        def __init__(self):
            self.sent = []

        async def send_message(self, **kwargs):
            self.sent.append(kwargs)

    monkeypatch.setattr(
        "gold_bot.telegram_outbox.SafetyGate.require_telegram_send",
        lambda: None,
    )
    db = tmp_path / "signals-only-outbox.sqlite3"
    payload = {
        "messages": [{
            "kind": "text",
            "chat_id": 123,
            "text": (
                "Signal: PUT\nMode: SIGNALS ONLY\n"
                "Execution: NOT_APPLICABLE\n"
                "Performance basis: gross signal price movement only"
            ),
        }]
    }

    with engine_environment_scope({
        "GOLD_SIGNALS_ONLY": "1",
        "UNIFIED_DRY_RUN": "1",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        first = enqueue(db, "signals-only:signal:1:chat:123", payload)
        duplicate = enqueue(db, "signals-only:signal:1:chat:123", payload)
        assert first == duplicate
        first_bot = FakeBot()
        first_dispatch = asyncio.run(
            dispatch_telegram_outbox(str(db), first_bot)
        )

        # Simulate dispatcher/process replacement: reopen the same durable DB
        # with a new Bot object and a fresh event loop.
        restarted_bot = FakeBot()
        replay_dispatch = asyncio.run(
            dispatch_telegram_outbox(str(db), restarted_bot)
        )

    assert first_dispatch == {"claimed": 1, "delivered": 1, "retried": 0}
    assert replay_dispatch == {"claimed": 0, "delivered": 0, "retried": 0}
    assert len(first_bot.sent) == 1
    assert restarted_bot.sent == []
    assert "Mode: SIGNALS ONLY" in first_bot.sent[0]["text"]


def test_signals_only_scanner_persists_broadcast_candidate_without_execution(
    monkeypatch,
):
    import gold_bot.gold_bot as gold

    class StopAfterOneCycle(Exception):
        pass

    class FixedDateTime(DateTime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 23, 11, 0, tzinfo=tz or timezone.utc)

    class FixedDateTimeModule:
        datetime = FixedDateTime
        timezone = __import__("datetime").timezone
        timedelta = __import__("datetime").timedelta

    persisted = []
    sleep_calls = {"count": 0}

    async def stop_after_one_cycle(_seconds):
        sleep_calls["count"] += 1
        if sleep_calls["count"] > 1:
            raise StopAfterOneCycle()

    async def persist(_app, direction, report, alert_text, deliveries, now):
        persisted.append({
            "direction": direction,
            "report": report,
            "alert_text": alert_text,
            "deliveries": deliveries,
        })

    monkeypatch.setattr(gold, "datetime", FixedDateTimeModule)
    monkeypatch.setattr(gold.asyncio, "sleep", stop_after_one_cycle)
    monkeypatch.setattr(gold, "_admin_commands_only", lambda: False)
    monkeypatch.setattr(gold, "_auto_scanner_enabled", lambda: True)
    monkeypatch.setattr(gold, "_broadcast_enabled", lambda: True)
    monkeypatch.setattr(gold, "SUBSCRIBERS", {123})
    monkeypatch.setattr(gold, "LAST_ALERT_SIG", {"sig": "WAIT", "ts": 0.0})
    monkeypatch.setattr(
        gold, "check_gold_news_status",
        lambda *_args, **_kwargs: {"danger": False, "available": True},
    )
    def analyze_for_radar(timeframe, context_out=None):
        candles = [{"data_provider": "ctrader"}]
        if context_out is not None:
            context_out.update({"ltf": candles, "htf": candles})
        return "PUT", f"📌 الإشارة: **PUT** ({timeframe})"

    monkeypatch.setattr(gold, "analyze_gold", analyze_for_radar)
    monkeypatch.setattr(
        gold, "validate_signal_performance_config",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("spread configuration must not be required")
        ),
    )
    monkeypatch.setattr(
        gold, "evaluate_signal_performance_risk",
        lambda *args, **kwargs: {
            "allowed": True,
            "reason": "Gross signal performance risk OK.",
            "trades": 0,
            "gross_return_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "commission_status": "NOT_REQUIRED",
            "execution_eligibility": "NOT_APPLICABLE",
            "performance_basis": "gross_signal_price_movement_only",
        },
    )
    monkeypatch.setattr(
        gold, "gold_outbox_messages",
        lambda subscriber, direction, text: [{
            "chat_id": subscriber, "kind": "text", "text": text,
        }],
    )
    monkeypatch.setattr(gold, "_persist_scanner_signal_and_mark", persist)

    async def scenario():
        with engine_environment_scope({
            "GOLD_SIGNALS_ONLY": "1",
            "GOLD_EXECUTION_COSTS_JSON": "",
            "GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT": "2.0",
            "ZAQORA_UNIFIED_MODE": "1",
        }):
            with pytest.raises(StopAfterOneCycle):
                await gold.auto_scanner_loop(SimpleNamespace(bot=object()))

    asyncio.run(scenario())

    assert len(persisted) == 1
    item = persisted[0]
    assert item["direction"] == "PUT"
    assert len(item["deliveries"]) == 1
    assert item["deliveries"][0][0] == "chat:123"
    assert "Signal decision: PUT" in item["report"]
    assert "Execution eligibility: NOT_APPLICABLE" in item["report"]
    assert "Execution eligibility: NOT_APPLICABLE" in item["alert_text"]


def test_signals_only_gemini_shadow_returns_original_signal(monkeypatch):
    from gold_bot import ai_validator

    def fake_request(_request):
        return {
            "candidates": [{
                "content": {
                    "parts": [{
                        "text": (
                            '{"verdict":"contradicts","confidence":97,'
                            '"rationale":"test-only advisory result"}'
                        )
                    }]
                }
            }]
        }

    monkeypatch.setattr(ai_validator, "_request_with_retries", fake_request)
    monkeypatch.setattr(ai_validator, "_audit", lambda _record: None)
    with engine_environment_scope({
        "GOLD_SIGNALS_ONLY": "1",
        "GOLD_AI_SHADOW_ENABLED": "1",
        "GEMINI_API_KEY": "test-fixture-not-a-credential",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        assert ai_validator.verify_signal_with_gemini(
            "XAU/USD", "5m", "PUT", "test market context"
        ) == "PUT"
        assert ai_validator.verify_signal_with_gemini(
            "XAU/USD", "5m", "CALL", "test market context"
        ) == "CALL"



def test_signals_only_status_refresh_preserves_gemini_advisory_text():
    import gold_bot.gold_bot as gold

    with engine_environment_scope({
        "GOLD_SIGNALS_ONLY": "1",
        "GOLD_EXECUTION_COSTS_JSON": "",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        report = gold._signals_only_report("📌 الإشارة: **PUT**", "PUT")
        report += "\n\nGemini advisory: observation only"
        refreshed = gold._signals_only_report(report, "PUT")

    assert "Gemini advisory: observation only" in refreshed
    assert refreshed.count("Signal decision: PUT") == 1
    assert "Execution eligibility: NOT_APPLICABLE" in refreshed
