"""Fail-closed safety checks for the standalone engine."""
import pytest

from gold_bot.safety import SafetyGate, SafetyGateBlocked


def test_safety_gate_defaults_to_fail_closed(monkeypatch):
    monkeypatch.setattr(SafetyGate, "_default_environment", None)
    monkeypatch.delenv("UNIFIED_DRY_RUN", raising=False)
    assert SafetyGate.dry_run_enabled() is True

    with pytest.raises(SafetyGateBlocked):
        SafetyGate.require_market_data()
    with pytest.raises(SafetyGateBlocked):
        SafetyGate.require_ai_provider()
    with pytest.raises(SafetyGateBlocked):
        SafetyGate.require_telegram_send()
    with pytest.raises(SafetyGateBlocked):
        SafetyGate.require_polling()


def test_safety_gate_requires_explicit_opt_in(monkeypatch):
    monkeypatch.setattr(SafetyGate, "_default_environment", None)
    monkeypatch.setenv("UNIFIED_DRY_RUN", "0")
    assert SafetyGate.dry_run_enabled() is False

    SafetyGate.require_market_data()
    SafetyGate.require_ai_provider()
    SafetyGate.require_telegram_send()
    SafetyGate.require_polling()


def test_safety_gate_rejects_ambiguous_boolean(monkeypatch):
    monkeypatch.setattr(SafetyGate, "_default_environment", None)
    monkeypatch.setenv("UNIFIED_DRY_RUN", "sometimes")
    with pytest.raises(ValueError, match="UNIFIED_DRY_RUN"):
        SafetyGate.dry_run_enabled()


def test_admin_polling_requires_explicit_admin_only_mode():
    SafetyGate.require_admin_polling(
        admin_commands_only=True,
        environ={"UNIFIED_DRY_RUN": "1"},
    )
    with pytest.raises(SafetyGateBlocked):
        SafetyGate.require_admin_polling(
            admin_commands_only=True,
            environ={"UNIFIED_DRY_RUN": "0"},
        )
    with pytest.raises(SafetyGateBlocked):
        SafetyGate.require_admin_polling(
            admin_commands_only=False,
            environ={"UNIFIED_DRY_RUN": "1"},
        )



def test_market_diagnostics_scope_allows_market_data_only_under_dry_run(monkeypatch):
    from gold_bot.safety import market_diagnostics_readonly_scope

    monkeypatch.setattr(SafetyGate, "_default_environment", None)
    monkeypatch.setenv("UNIFIED_DRY_RUN", "1")

    with market_diagnostics_readonly_scope():
        SafetyGate.require_market_data()
        with pytest.raises(SafetyGateBlocked):
            SafetyGate.require_ai_provider()
        with pytest.raises(SafetyGateBlocked):
            SafetyGate.require_telegram_send()
        with pytest.raises(SafetyGateBlocked):
            SafetyGate.require_polling()

    # The capability is revoked automatically on leaving its context.
    with pytest.raises(SafetyGateBlocked):
        SafetyGate.require_market_data()
    assert SafetyGate.dry_run_enabled() is True



def test_process_environment_zero_overrides_configured_dry_run_one(monkeypatch):
    monkeypatch.setattr(
        SafetyGate,
        "_default_environment",
        {"UNIFIED_DRY_RUN": "1"},
    )
    monkeypatch.setenv("UNIFIED_DRY_RUN", "0")

    assert SafetyGate.dry_run_enabled() is False


def test_process_environment_one_overrides_configured_dry_run_zero(monkeypatch):
    monkeypatch.setattr(
        SafetyGate,
        "_default_environment",
        {"UNIFIED_DRY_RUN": "0"},
    )
    monkeypatch.setenv("UNIFIED_DRY_RUN", "1")

    assert SafetyGate.dry_run_enabled() is True
