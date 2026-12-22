import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
ENGINES = (
    ("gold_bot", "GOLD", "XAU/USD"),
    ("qawi_bot", "QAWI", "EUR/USD"),
)


def _load_engine(module_name, directory):
    path = ROOT / directory / "risk_engine.py"
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("directory", "prefix", "symbol"),
    ENGINES,
    ids=("gold", "forex"),
)
def test_required_symbol_costs_are_mandatory_in_unified_mode(
    monkeypatch, directory, prefix, symbol
):
    monkeypatch.setenv("ZAQORA_UNIFIED_MODE", "1")
    monkeypatch.setenv("RISK_COSTS_JSON", json.dumps({
        symbol: {"spread_price": 0, "commission_bps_round_turn": 0}
    }))
    monkeypatch.setenv(f"{prefix}_RISK_COSTS_JSON", "{}")
    monkeypatch.setenv(f"{prefix}_RISK_MAX_DAILY_DRAWDOWN_PCT", "2")

    engine = _load_engine(f"{prefix.lower()}_risk_missing_costs", directory)
    valid, reason = engine.validate_risk_config((symbol,))

    assert valid is False
    assert symbol in reason


@pytest.mark.parametrize(
    ("directory", "prefix", "symbol"),
    ENGINES,
    ids=("gold", "forex"),
)
def test_valid_namespaced_costs_pass_risk_configuration(
    monkeypatch, directory, prefix, symbol
):
    monkeypatch.setenv("ZAQORA_UNIFIED_MODE", "1")
    monkeypatch.setenv(f"{prefix}_RISK_MAX_DAILY_DRAWDOWN_PCT", "2.0")
    monkeypatch.setenv(
        f"{prefix}_RISK_COSTS_JSON",
        json.dumps({
            symbol: {
                "spread_price": 0.01,
                "commission_bps_round_turn": 0.0,
            }
        }),
    )

    engine = _load_engine(f"{prefix.lower()}_risk_valid_costs", directory)
    assert engine.validate_risk_config((symbol,)) == (
        True, "risk configuration valid"
    )


@pytest.mark.parametrize(
    ("directory", "prefix", "symbol"),
    ENGINES,
    ids=("gold", "forex"),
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
def test_invalid_symbol_costs_fail_closed(
    monkeypatch, directory, prefix, symbol, costs
):
    monkeypatch.setenv("ZAQORA_UNIFIED_MODE", "1")
    monkeypatch.setenv(f"{prefix}_RISK_MAX_DAILY_DRAWDOWN_PCT", "2.0")
    monkeypatch.setenv(
        f"{prefix}_RISK_COSTS_JSON", json.dumps({symbol: costs})
    )

    engine = _load_engine(f"{prefix.lower()}_risk_invalid_costs", directory)
    valid, reason = engine.validate_risk_config((symbol,))

    assert valid is False
    assert symbol in reason


@pytest.mark.parametrize(
    ("directory", "prefix", "symbol"),
    ENGINES,
    ids=("gold", "forex"),
)
def test_nonfinite_or_nonpositive_drawdown_limit_fails_closed(
    monkeypatch, directory, prefix, symbol
):
    monkeypatch.setenv("ZAQORA_UNIFIED_MODE", "1")
    monkeypatch.setenv(
        f"{prefix}_RISK_COSTS_JSON",
        json.dumps({
            symbol: {"spread_price": 0.01, "commission_bps_round_turn": 0}
        }),
    )
    monkeypatch.setenv(f"{prefix}_RISK_MAX_DAILY_DRAWDOWN_PCT", "nan")

    engine = _load_engine(f"{prefix.lower()}_risk_bad_limit", directory)
    valid, reason = engine.validate_risk_config((symbol,))

    assert valid is False
    assert "invalid risk limit" in reason
