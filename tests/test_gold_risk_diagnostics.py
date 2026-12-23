import json
import pytest

from tools import gold_risk_diagnostics as diagnostics


def test_signals_only_diagnostics_use_gross_performance_path(monkeypatch):
    env = {
        "GOLD_SIGNALS_ONLY": "1",
        "GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT": "2.0",
    }

    monkeypatch.setattr(
        diagnostics, "load_gold_environment", lambda environ=None: env
    )
    monkeypatch.setattr(
        diagnostics, "gold_signals_only_enabled", lambda environ=None: True
    )
    monkeypatch.setattr(
        diagnostics,
        "validate_signal_performance_config",
        lambda symbols, environ=None: (True, "signal-performance configuration valid"),
    )

    def forbidden(*args, **kwargs):
        pytest.fail("Signals-only must not use legacy cost-adjusted risk.")

    monkeypatch.setattr(diagnostics, "validate_risk_config", forbidden)
    monkeypatch.setattr(diagnostics, "evaluate_daily_risk", forbidden)

    monkeypatch.setattr(
        diagnostics,
        "evaluate_signal_performance_risk",
        lambda *args, **kwargs: {
            "allowed": True,
            "reason": "Daily gross signal-performance risk OK.",
            "trades": 0,
            "rejected_rows": 0,
            "gross_return_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "data_valid": True,
        },
    )

    report = diagnostics.build_report("unused-test-db")

    assert report["allowed"] is True
    assert report["risk_mode"] == "signals_only_gross"
    assert report["risk_config_valid"] is True
    assert report["daily_risk_history"] == "READ_ONLY"
    assert report["commission_status"] == "NOT_REQUIRED"
    assert report["execution_eligibility"] == "NOT_APPLICABLE"
    assert report["max_daily_drawdown_pct"] == 2.0


def test_legacy_diagnostics_keep_cost_validation(monkeypatch):
    env = {
        "GOLD_SIGNALS_ONLY": "0",
        "RISK_MAX_DAILY_DRAWDOWN_PCT": "2.0",
        "RISK_COSTS_JSON": (
            '{"XAU/USD":{"spread_price":0.25,'
            '"commission_bps_round_turn":0}}'
        ),
    }

    monkeypatch.setattr(
        diagnostics, "load_gold_environment", lambda environ=None: env
    )
    monkeypatch.setattr(
        diagnostics, "gold_signals_only_enabled", lambda environ=None: False
    )

    calls = {}

    def validate(symbols, environ=None):
        calls["validated"] = True
        return True, "risk configuration valid"

    def evaluate(*args, **kwargs):
        calls["evaluated"] = True
        calls["costs_json"] = kwargs["costs_json"]
        return {
            "allowed": True,
            "reason": "Daily risk limits OK.",
            "trades": 0,
            "costs_complete": True,
        }

    monkeypatch.setattr(diagnostics, "validate_risk_config", validate)
    monkeypatch.setattr(diagnostics, "evaluate_daily_risk", evaluate)

    def forbidden(*args, **kwargs):
        pytest.fail("Legacy mode must not use the Signals-only evaluator.")

    monkeypatch.setattr(
        diagnostics, "validate_signal_performance_config", forbidden
    )
    monkeypatch.setattr(
        diagnostics, "evaluate_signal_performance_risk", forbidden
    )

    report = diagnostics.build_report("unused-test-db")

    assert report["allowed"] is True
    assert report["risk_mode"] == "legacy_cost_adjusted"
    assert calls["validated"] is True
    assert calls["evaluated"] is True
    assert '"spread_price":0.25' in calls["costs_json"]


def test_invalid_signals_only_config_does_not_read_history(monkeypatch):
    env = {"GOLD_SIGNALS_ONLY": "1"}

    monkeypatch.setattr(
        diagnostics, "load_gold_environment", lambda environ=None: env
    )
    monkeypatch.setattr(
        diagnostics, "gold_signals_only_enabled", lambda environ=None: True
    )
    monkeypatch.setattr(
        diagnostics,
        "validate_signal_performance_config",
        lambda symbols, environ=None: (False, "invalid drawdown limit"),
    )

    def forbidden(*args, **kwargs):
        pytest.fail("Risk history must not be read when configuration is invalid.")

    monkeypatch.setattr(diagnostics, "evaluate_signal_performance_risk", forbidden)
    monkeypatch.setattr(diagnostics, "evaluate_daily_risk", forbidden)

    report = diagnostics.build_report("unused-test-db")

    assert report["allowed"] is False
    assert report["risk_config_valid"] is False
    assert report["risk_mode"] == "signals_only_gross"
    assert report["daily_risk_history"] == "NOT_READ"
    assert report["risk_config_reason"] == "invalid drawdown limit"



def test_report_uses_dotenv_snapshot_and_ignores_shell_risk_overrides(monkeypatch):
    costs = '{"XAU/USD":{"spread_price":0.25,"commission_bps_round_turn":0}}'
    snapshot = {
        "ZAQORA_UNIFIED_MODE": "1",
        "GOLD_RISK_COSTS_JSON": costs,
        "GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT": "2.0",
    }

    monkeypatch.setattr(
        diagnostics, "load_gold_environment",
        lambda environ=None: snapshot,
    )
    monkeypatch.setattr(
        diagnostics.os, "environ",
        {
            "GOLD_RISK_COSTS_JSON": "{malformed-shell-json}",
            "RISK_MAX_DAILY_DRAWDOWN_PCT": "not-a-number",
        },
    )
    monkeypatch.setattr(
        diagnostics,
        "validate_risk_config",
        lambda symbols, *, environ: (True, "risk configuration valid"),
    )

    captured = {}

    def evaluate(db_path, bot_names, **kwargs):
        captured.update(kwargs)
        return {"allowed": True, "trades": 0, "costs_complete": True}

    monkeypatch.setattr(diagnostics, "evaluate_daily_risk", evaluate)

    report = diagnostics.build_report("unused.sqlite")

    assert report["allowed"] is True
    assert report["risk_mode"] == "legacy_cost_adjusted"
    assert report["ignored_process_overrides"] == [
        "GOLD_RISK_COSTS_JSON",
        "RISK_MAX_DAILY_DRAWDOWN_PCT",
    ]
    assert captured["costs_json"] == costs
    assert captured["max_drawdown_pct"] == 2.0
    assert "{malformed-shell-json}" not in json.dumps(report)


def test_invalid_dotenv_risk_config_fails_closed_without_reading_ledger(monkeypatch):
    snapshot = {
        "ZAQORA_UNIFIED_MODE": "1",
        "GOLD_RISK_COSTS_JSON": "{bad",
    }

    monkeypatch.setattr(
        diagnostics, "load_gold_environment",
        lambda environ=None: snapshot,
    )
    monkeypatch.setattr(diagnostics.os, "environ", {})
    monkeypatch.setattr(
        diagnostics,
        "validate_risk_config",
        lambda symbols, *, environ: (
            False, "invalid risk limit or RISK_COSTS_JSON"
        ),
    )

    def forbidden(*args, **kwargs):
        pytest.fail("Ledger must not be read when legacy risk config is invalid.")

    monkeypatch.setattr(diagnostics, "evaluate_daily_risk", forbidden)
    monkeypatch.setattr(diagnostics, "evaluate_signal_performance_risk", forbidden)

    report = diagnostics.build_report("unused.sqlite")

    assert report["allowed"] is False
    assert report["risk_config_valid"] is False
    assert report["risk_mode"] == "legacy_cost_adjusted"
    assert report["daily_risk_history"] == "NOT_READ"
