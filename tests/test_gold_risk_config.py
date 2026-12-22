from gold_bot import gold_bot as gold
from gold_bot import risk_engine


def test_gold_direction_is_blocked_when_risk_config_is_invalid(monkeypatch):
    monkeypatch.setattr(gold, "validate_risk_config", lambda symbols: (False, "missing XAU/USD costs"))
    monkeypatch.setattr(gold, "evaluate_daily_risk", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("risk evaluation must not run")))
    direction, report = gold._apply_gold_risk("CALL", "candidate signal")
    assert direction == "WAIT"
    assert "RISK_CONFIG_INVALID" in report


def test_gold_risk_costs_accept_legacy_key_in_gold_environment():
    costs = '{"XAU/USD":{"spread_price":0.25,"commission_bps_round_turn":0}}'
    snapshot = {"RISK_COSTS_JSON": costs}
    assert risk_engine.validate_risk_config(
        ("XAU/USD",), environ=snapshot
    ) == (True, "risk configuration valid")


def test_gold_scoped_risk_costs_take_precedence_over_legacy_key():
    valid = '{"XAU/USD":{"spread_price":0.25,"commission_bps_round_turn":0}}'
    invalid = '{"XAU/USD":{"spread_price":-1,"commission_bps_round_turn":0}}'
    snapshot = {
        "GOLD_RISK_COSTS_JSON": invalid,
        "RISK_COSTS_JSON": valid,
    }
    assert risk_engine.validate_risk_config(
        ("XAU/USD",), environ=snapshot
    )[0] is False


def test_risk_validation_uses_explicit_snapshot_instead_of_runtime_environment(monkeypatch):
    monkeypatch.setenv("GOLD_RISK_COSTS_JSON", "{malformed")
    snapshot = {
        "GOLD_RISK_COSTS_JSON": '{"XAU/USD":{"spread_price":0.25,"commission_bps_round_turn":0}}'
    }
    assert risk_engine.validate_risk_config(
        ("XAU/USD",), environ=snapshot
    ) == (True, "risk configuration valid")
