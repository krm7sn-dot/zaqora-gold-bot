from gold_bot import gold_bot as gold
from gold_bot import risk_engine


def test_gold_direction_is_blocked_when_risk_config_is_invalid(monkeypatch):
    monkeypatch.setattr(gold, "_gold_signals_only_enabled", lambda: False)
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



def test_signals_only_validation_does_not_require_spread_configuration():
    from gold_bot.config import engine_environment_scope

    with engine_environment_scope({
        "GOLD_SIGNALS_ONLY": "1",
        "GOLD_EXECUTION_COSTS_JSON": "",
        "GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT": "2.0",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        assert risk_engine.validate_signal_performance_config(("XAU/USD",)) == (
            True, "signal-performance configuration valid"
        )


def test_signals_only_signal_performance_uses_gross_movement_only():
    report = risk_engine.calculate_signal_performance_risk(
        [("XAU/USD", "CALL", 100.0, 101.0, "WIN")],
        None,
        2.0,
    )

    assert report["allowed"] is True
    assert report["gross_return_pct"] == 1.0
    assert report["data_valid"] is True
    assert "costs_complete" not in report
    assert "unpriced_symbols" not in report
    assert report["commission_status"] == "NOT_REQUIRED"
    assert report["execution_eligibility"] == "NOT_APPLICABLE"
    assert report["performance_basis"] == "gross_signal_price_movement_only"
    assert "spread_cost_pct" not in report
    assert "return_after_spread_pct" not in report
    assert "commission_bps_round_turn" not in str(report)


def test_signals_only_daily_signal_performance_reads_ledger_without_commission(tmp_path):
    import sqlite3
    import time
    from gold_bot.config import engine_environment_scope

    db = tmp_path / "signal-performance.sqlite3"
    now = int(time.time())
    with sqlite3.connect(db) as conn:
        conn.execute(
            """CREATE TABLE signal_events (
                event_id INTEGER PRIMARY KEY,
                event_type TEXT NOT NULL,
                event_ts INTEGER NOT NULL,
                bot TEXT NOT NULL,
                symbol TEXT NOT NULL,
                direction TEXT NOT NULL,
                entry_price REAL NOT NULL,
                exit_price REAL NOT NULL,
                result TEXT NOT NULL
            )"""
        )
        conn.execute(
            "INSERT INTO signal_events VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("SIGNAL_EVALUATED", now, "Zaqora Gold", "XAU/USD", "CALL", 100, 101, "WIN"),
        )

    with engine_environment_scope({
        "GOLD_SIGNALS_ONLY": "1",
        "GOLD_EXECUTION_COSTS_JSON": "",
        "GOLD_RISK_MAX_DAILY_DRAWDOWN_PCT": "2.0",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        report = risk_engine.evaluate_signal_performance_risk(
            db, ("Zaqora Gold",), now=now, required_symbols=("XAU/USD",)
        )

    assert report["allowed"] is True
    assert report["trades"] == 1
    assert report["gross_return_pct"] == 1.0
    assert report["data_valid"] is True
    assert "costs_complete" not in report
    assert "unpriced_symbols" not in report
    assert report["commission_status"] == "NOT_REQUIRED"
    assert report["execution_eligibility"] == "NOT_APPLICABLE"
    assert report["performance_basis"] == "gross_signal_price_movement_only"


def test_legacy_mode_remains_fail_closed_when_execution_costs_are_missing():
    from gold_bot.config import engine_environment_scope, gold_signals_only_enabled

    with engine_environment_scope({
        "GOLD_SIGNALS_ONLY": "0",
        "RISK_COSTS_JSON": "{}",
        "ZAQORA_UNIFIED_MODE": "1",
    }):
        assert gold_signals_only_enabled() is False
        assert risk_engine.validate_risk_config(("XAU/USD",))[0] is False
