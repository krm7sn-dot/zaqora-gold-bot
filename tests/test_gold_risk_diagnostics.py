"""Tests for local Gold risk diagnostics environment isolation."""
import json

from tools import gold_risk_diagnostics as diagnostics


def test_report_uses_dotenv_snapshot_and_ignores_shell_risk_overrides(monkeypatch):
    costs = '{"XAU/USD":{"spread_price":0.25,"commission_bps_round_turn":0}}'
    snapshot = {
        "ZAQORA_UNIFIED_MODE": "1",
        "GOLD_RISK_COSTS_JSON": costs,
        "GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT": "2.0",
    }
    monkeypatch.setattr(diagnostics, "load_engine_config",
                        lambda name, base: type("Config", (), {"values": snapshot})())
    monkeypatch.setattr(diagnostics.os, "environ", {
        "GOLD_RISK_COSTS_JSON": "{malformed-shell-json}",
        "RISK_MAX_DAILY_DRAWDOWN_PCT": "not-a-number",
    })
    monkeypatch.setattr(diagnostics, "validate_risk_config",
                        lambda symbols, *, environ: (True, "risk configuration valid"))
    captured = {}

    def evaluate(db_path, bot_names, **kwargs):
        captured.update(kwargs)
        return {"allowed": True, "trades": 0, "costs_complete": True}

    monkeypatch.setattr(diagnostics, "evaluate_daily_risk", evaluate)
    report = diagnostics.build_report("unused.sqlite")

    assert report["allowed"] is True
    assert report["ignored_process_overrides"] == [
        "GOLD_RISK_COSTS_JSON", "RISK_MAX_DAILY_DRAWDOWN_PCT"
    ]
    assert captured["costs_json"] == costs
    assert captured["max_drawdown_pct"] == 2.0
    assert "{malformed-shell-json}" not in json.dumps(report)


def test_invalid_dotenv_risk_config_fails_closed_without_reading_ledger(monkeypatch):
    snapshot = {"ZAQORA_UNIFIED_MODE": "1", "GOLD_RISK_COSTS_JSON": "{bad"}
    monkeypatch.setattr(diagnostics, "load_engine_config",
                        lambda name, base: type("Config", (), {"values": snapshot})())
    monkeypatch.setattr(diagnostics, "validate_risk_config",
                        lambda symbols, *, environ: (False, "invalid risk limit or RISK_COSTS_JSON"))
    monkeypatch.setattr(
        diagnostics, "evaluate_daily_risk",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("ledger must not be read")),
    )

    report = diagnostics.build_report("unused.sqlite")

    assert report["allowed"] is False
    assert report["risk_config_valid"] is False
    assert report["daily_risk_history"] == "NOT_READ"
