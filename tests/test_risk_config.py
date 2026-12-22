import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_gold_engine(module_name):
    path = ROOT / "gold_bot" / "risk_engine.py"
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_gold_required_symbol_costs_are_mandatory_in_unified_mode(monkeypatch):
    monkeypatch.setenv("ZAQORA_UNIFIED_MODE", "1")
    monkeypatch.setenv("RISK_COSTS_JSON", json.dumps({
        "XAU/USD": {"spread_price": 0, "commission_bps_round_turn": 0}
    }))
    monkeypatch.setenv("GOLD_RISK_COSTS_JSON", "{}")
    monkeypatch.setenv("GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT", "2")

    engine = _load_gold_engine("gold_risk_missing_costs")
    valid, reason = engine.validate_risk_config(("XAU/USD",))
    assert valid is False
    assert "XAU/USD" in reason


def test_gold_valid_namespaced_costs_pass_risk_configuration(monkeypatch):
    monkeypatch.setenv("ZAQORA_UNIFIED_MODE", "1")
    monkeypatch.setenv("GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT", "2.0")
    monkeypatch.setenv("GOLD_RISK_COSTS_JSON", json.dumps({
        "XAU/USD": {"spread_price": 0.01, "commission_bps_round_turn": 0.0}
    }))
    engine = _load_gold_engine("gold_risk_valid_costs")
    assert engine.validate_risk_config(("XAU/USD",)) == (
        True, "risk configuration valid"
    )


@pytest.mark.parametrize(
    "costs",
    [
        {"spread_price": -0.01, "commission_bps_round_turn": 0},
        {"spread_price": 0.01, "commission_bps_round_turn": -1},
        {"spread_price": "nan", "commission_bps_round_turn": 0},
        {"spread_price": 0.01},
    ],
)
def test_gold_invalid_symbol_costs_fail_closed(monkeypatch, costs):
    monkeypatch.setenv("ZAQORA_UNIFIED_MODE", "1")
    monkeypatch.setenv("GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT", "2.0")
    monkeypatch.setenv("GOLD_RISK_COSTS_JSON", json.dumps({"XAU/USD": costs}))
    engine = _load_gold_engine("gold_risk_invalid_costs")
    valid, reason = engine.validate_risk_config(("XAU/USD",))
    assert valid is False
    assert "XAU/USD" in reason


def test_gold_nonfinite_or_nonpositive_drawdown_limit_fails_closed(monkeypatch):
    monkeypatch.setenv("ZAQORA_UNIFIED_MODE", "1")
    monkeypatch.setenv("GOLD_RISK_COSTS_JSON", json.dumps({
        "XAU/USD": {"spread_price": 0.01, "commission_bps_round_turn": 0}
    }))
    monkeypatch.setenv("GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT", "nan")
    engine = _load_gold_engine("gold_risk_bad_limit")
    valid, reason = engine.validate_risk_config(("XAU/USD",))
    assert valid is False
    assert "invalid risk limit" in reason
