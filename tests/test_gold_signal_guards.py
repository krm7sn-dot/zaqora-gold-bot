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



def test_signals_only_keeps_signal_without_spread_or_commission(monkeypatch):
    from gold_bot.config import engine_environment_scope

    monkeypatch.setattr(
        gold_bot,
        "validate_signal_performance_config",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("spread configuration must not be required")
        ),
    )
    monkeypatch.setattr(
        gold_bot,
        "evaluate_signal_performance_risk",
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
        gold_bot,
        "validate_risk_config",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("legacy execution-cost validation must not run")
        ),
    )
    monkeypatch.setattr(
        gold_bot,
        "evaluate_daily_risk",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("legacy execution-cost risk must not run")
        ),
    )

    with engine_environment_scope({
        "GOLD_SIGNALS_ONLY": "1",
        "GOLD_SIGNAL_COSTS_JSON": "",
        "GOLD_EXECUTION_COSTS_JSON": "",
        "GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT": "2.0",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        direction, report = gold_bot._apply_gold_risk(
            "PUT", "Signal candidate: PUT"
        )

    assert direction == "PUT"
    assert "Signal decision: PUT" in report
    assert "Mode: SIGNALS ONLY" in report
    assert "Execution eligibility: NOT_APPLICABLE" in report
    assert "Performance basis: gross signal price movement only" in report
    assert "Commission status: INCOMPLETE" not in report
    assert "spread included / commission excluded" not in report

def test_signals_only_does_not_block_when_spread_config_is_absent(monkeypatch):
    from gold_bot.config import engine_environment_scope

    monkeypatch.setattr(
        gold_bot,
        "validate_signal_performance_config",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("spread configuration must not be required")
        ),
    )
    monkeypatch.setattr(
        gold_bot,
        "evaluate_signal_performance_risk",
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

    with engine_environment_scope({
        "GOLD_SIGNALS_ONLY": "1",
        "GOLD_SIGNAL_COSTS_JSON": "",
        "GOLD_EXECUTION_COSTS_JSON": "",
        "GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT": "2.0",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        direction, report = gold_bot._apply_gold_risk(
            "CALL", "Signal candidate: CALL"
        )

    assert direction == "CALL"
    assert "Signal decision: CALL" in report
    assert "SIGNAL_PERFORMANCE_CONFIG_INVALID" not in report
    assert "Execution eligibility: NOT_APPLICABLE" in report
