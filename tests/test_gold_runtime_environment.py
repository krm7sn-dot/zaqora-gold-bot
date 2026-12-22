import json

from gold_bot.config import engine_environment_scope


def test_ai_validator_reads_scope_entered_after_import():
    from gold_bot import ai_validator

    with engine_environment_scope({
        "GOLD_AI_SHADOW_ENABLED": "1",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        assert ai_validator._engine_setting("AI_SHADOW_ENABLED", "0") == "1"

    with engine_environment_scope({
        "GOLD_AI_SHADOW_ENABLED": "0",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        assert ai_validator._engine_setting("AI_SHADOW_ENABLED", "1") == "0"


def test_risk_engine_reads_current_scope_after_import():
    from gold_bot import risk_engine

    valid_costs = json.dumps({
        "XAU/USD": {
            "spread_price": 0.25,
            "commission_bps_round_turn": 0.0,
        }
    })
    with engine_environment_scope({
        "GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT": "1.5",
        "GOLD_RISK_COSTS_JSON": valid_costs,
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        assert risk_engine.validate_risk_config(("XAU/USD",))[0]

    with engine_environment_scope({
        "GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT": "1.5",
        "GOLD_RISK_COSTS_JSON": "{}",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        valid, reason = risk_engine.validate_risk_config(("XAU/USD",))
        assert not valid
        assert "XAU/USD" in reason


def test_news_filter_reads_current_scope_after_import():
    from gold_bot import news_filter

    with engine_environment_scope({"TD_API_KEY": "first-test-key"}):
        assert news_filter._get_td_key() == "first-test-key"

    with engine_environment_scope({"TD_API_KEY": "second-test-key"}):
        assert news_filter._get_td_key() == "second-test-key"


def test_gold_bot_provider_uses_scope_entered_after_import(monkeypatch):
    from gold_bot import gold_bot

    observed = {}

    def fake_fetch(interval, outputsize, *, environ, admin_commands_only, minimum_candles):
        observed["environ"] = environ
        observed["admin_commands_only"] = admin_commands_only
        observed["interval"] = interval
        return [{"close": 1.0}]

    monkeypatch.setattr(gold_bot, "fetch_preferred_gold_candles", fake_fetch)

    with engine_environment_scope({
        "TD_API_KEY": "scoped-test-key",
        "ADMIN_COMMANDS_ONLY": "1",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        assert gold_bot.fetch_gold_candles("5min") == [{"close": 1.0}]

    assert observed["environ"]["TD_API_KEY"] == "scoped-test-key"
    assert observed["admin_commands_only"] is True
    assert observed["interval"] == "5min"


def test_gold_bot_safety_configuration_uses_active_scope(monkeypatch):
    from gold_bot import gold_bot

    observed = {}
    monkeypatch.setattr(
        gold_bot.SafetyGate,
        "configure_environment",
        lambda _cls, environ: observed.update(environ),
    )

    with engine_environment_scope({
        "UNIFIED_DRY_RUN": "1",
        "GOLD_AI_SHADOW_ENABLED": "0",
    }):
        gold_bot._configure_standalone_safety()

    assert observed["UNIFIED_DRY_RUN"] == "1"
    assert observed["GOLD_AI_SHADOW_ENABLED"] == "0"



def test_gold_runtime_paths_are_fixed_at_import(monkeypatch, tmp_path):
    import importlib
    import os

    from gold_bot import gold_bot

    path_a = tmp_path / "A"
    path_b = tmp_path / "B"
    with engine_environment_scope({
        "GOLD_RUNTIME_DATA_DIR": str(path_a),
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        importlib.reload(gold_bot)
        expected_runtime = os.path.abspath(path_a)
        assert gold_bot.RUNTIME_DIR == expected_runtime
        assert gold_bot.STICKERS_PATH == os.path.join(expected_runtime, "stickers.json")
        assert gold_bot.SUBS_PATH == os.path.join(expected_runtime, "subscribers.json")

    with engine_environment_scope({
        "GOLD_RUNTIME_DATA_DIR": str(path_b),
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        assert gold_bot.RUNTIME_DIR == expected_runtime
        assert gold_bot.STICKERS_PATH == os.path.join(expected_runtime, "stickers.json")
        assert gold_bot.SUBS_PATH == os.path.join(expected_runtime, "subscribers.json")


def test_gold_operational_flags_read_the_active_scope_after_import():
    from gold_bot import gold_bot

    with engine_environment_scope({
        "ADMIN_COMMANDS_ONLY": "0",
        "TELEGRAM_POLLING_ONLY": "0",
        "GOLD_AUTO_SCANNER_ENABLED": "0",
        "GOLD_BROADCAST_ENABLED": "0",
        "ADMIN_ID": "111",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        assert gold_bot._admin_commands_only() is False
        assert gold_bot._telegram_polling_only() is False
        assert gold_bot._auto_scanner_enabled() is False
        assert gold_bot._broadcast_enabled() is False
        assert gold_bot._admin_id() == 111

    with engine_environment_scope({
        "ADMIN_COMMANDS_ONLY": "0",
        "TELEGRAM_POLLING_ONLY": "1",
        "GOLD_AUTO_SCANNER_ENABLED": "1",
        "GOLD_BROADCAST_ENABLED": "1",
        "ADMIN_ID": "222",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        assert gold_bot._admin_commands_only() is False
        assert gold_bot._telegram_polling_only() is True
        assert gold_bot._auto_scanner_enabled() is True
        assert gold_bot._broadcast_enabled() is True
        assert gold_bot._admin_id() == 222

    with engine_environment_scope({
        "ADMIN_COMMANDS_ONLY": "1",
        "TELEGRAM_POLLING_ONLY": "0",
        "GOLD_AUTO_SCANNER_ENABLED": "1",
        "GOLD_BROADCAST_ENABLED": "1",
        "ADMIN_ID": "333",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        assert gold_bot._admin_commands_only() is True
        assert gold_bot._telegram_polling_only() is False
        assert gold_bot._auto_scanner_enabled() is False
        assert gold_bot._broadcast_enabled() is False
        assert gold_bot._admin_id() == 333


def test_signal_tracker_td_key_reads_scope_entered_after_import():
    from gold_bot import signal_tracker

    with engine_environment_scope({"TD_API_KEY": "first-scoped-test-key"}):
        assert signal_tracker._td_key() == "first-scoped-test-key"

    with engine_environment_scope({"TD_API_KEY": "second-scoped-test-key"}):
        assert signal_tracker._td_key() == "second-scoped-test-key"
