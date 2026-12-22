import pytest

from unified_bot.safety import SafetyGate, SafetyGateBlocked


def test_safety_gate_defaults_to_fail_closed(monkeypatch):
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
    monkeypatch.setenv("UNIFIED_DRY_RUN", "0")
    assert SafetyGate.dry_run_enabled() is False
    SafetyGate.require_market_data()
    SafetyGate.require_ai_provider()
    SafetyGate.require_telegram_send()
    SafetyGate.require_polling()


def test_safety_gate_rejects_ambiguous_boolean(monkeypatch):
    monkeypatch.setenv("UNIFIED_DRY_RUN", "sometimes")
    with pytest.raises(ValueError, match="UNIFIED_DRY_RUN"):
        SafetyGate.dry_run_enabled()


@pytest.mark.parametrize("module_name", ["gold_bot.risk_engine", "qawi_bot.risk_engine"])
def test_risk_engine_rejects_bad_rows_and_incomplete_cost_config(module_name, monkeypatch):
    import importlib

    risk = importlib.import_module(module_name)
    costs = {
        "EUR/USD": {
            "spread_price": 0.0001,
            "commission_bps_round_turn": 1.0,
        }
    }
    report = risk.calculate_daily_risk(
        [
            ("EUR/USD", "CALL", 1.10, 1.11, "WIN"),
            ("EUR/USD", "BUY", 1.10, 1.11, "WIN"),
            ("EUR/USD", "CALL", 1.10, None, "WIN"),
            ("EUR/USD", "CALL", 1.10, 1.11),
        ],
        costs,
    )
    assert report["allowed"] is False
    assert report["costs_complete"] is False
    assert report["rejected_rows"] == 3
    assert "Rejected invalid risk row(s): 3" in report["reason"]


@pytest.mark.parametrize(
    ("module_name", "prefix"),
    [("gold_bot.risk_engine", "GOLD"), ("qawi_bot.risk_engine", "QAWI")],
)
def test_risk_config_validation_requires_costs_for_requested_symbols(module_name, prefix, monkeypatch):
    import importlib

    monkeypatch.setenv("ZAQORA_UNIFIED_MODE", "1")
    risk = importlib.reload(importlib.import_module(module_name))
    monkeypatch.setenv(f"{prefix}_RISK_MAX_DAILY_DRAWDOWN_PCT", "2.0")
    monkeypatch.setenv(f"{prefix}_RISK_COSTS_JSON", "{}")
    valid, reason = risk.validate_risk_config(("EUR/USD",))
    assert valid is False
    assert "EUR/USD" in reason

    monkeypatch.setenv(
        f"{prefix}_RISK_COSTS_JSON",
        '{"EUR/USD":{"spread_price":0.0001,"commission_bps_round_turn":1}}',
    )
    # Risk engines intentionally retain an immutable settings snapshot.
    # Re-import after changing the simulated engine environment.
    risk = importlib.reload(risk)
    valid, reason = risk.validate_risk_config(("EUR/USD",))
    assert valid is True


def test_gold_direction_is_blocked_when_risk_config_is_invalid(monkeypatch):
    from gold_bot import gold_bot as gold

    monkeypatch.setattr(gold, "validate_risk_config", lambda symbols: (False, "missing XAU/USD costs"))
    monkeypatch.setattr(
        gold,
        "evaluate_daily_risk",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("risk evaluation must not run")),
    )
    direction, report = gold._apply_gold_risk("CALL", "candidate signal")
    assert direction == "WAIT"
    assert "RISK_CONFIG_INVALID" in report
