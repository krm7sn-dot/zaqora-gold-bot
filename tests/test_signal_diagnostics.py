import ast
import io
import importlib.util
import json
from pathlib import Path
import urllib.error
import urllib.request

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "signal_diagnostics.py"


def load_tool():
    spec = importlib.util.spec_from_file_location("signal_diagnostics_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_requires_explicit_confirmation_before_any_provider_access(monkeypatch, capsys):
    module = load_tool()
    monkeypatch.setattr(module, "run_diagnostic",
                        lambda: (_ for _ in ()).throw(AssertionError("must not run")))
    with pytest.raises(SystemExit) as exc:
        module.main([])
    assert exc.value.code == 2
    assert "--confirm-read-only" in capsys.readouterr().err


def test_environment_rejects_dry_run_disabled(monkeypatch):
    module = load_tool()
    monkeypatch.setenv("UNIFIED_DRY_RUN", "0")
    with pytest.raises(module.DiagnosticError, match="UNIFIED_DRY_RUN"):
        module._environment()


def test_provider_scope_allows_only_get_for_two_data_providers(monkeypatch):
    from unified_bot import provider
    from unified_bot.safety import SafetyGateBlocked

    get_td = urllib.request.Request("https://api.twelvedata.com/time_series", method="GET")
    get_calendar = urllib.request.Request("https://nfs.faireconomy.media/ff_calendar_thisweek.json", method="GET")
    post_td = urllib.request.Request("https://api.twelvedata.com/time_series", data=b"x", method="POST")
    get_gemini = urllib.request.Request("https://generativelanguage.googleapis.com/gemini", method="GET")
    wrong_host = urllib.request.Request("https://evil.example/time_series", method="GET")
    wrong_path = urllib.request.Request("https://api.twelvedata.com/other", method="GET")

    monkeypatch.setenv("UNIFIED_DRY_RUN", "1")
    with pytest.raises(SafetyGateBlocked):
        provider.request_json("twelve_data", get_td, timeout=1)
    with pytest.raises(SafetyGateBlocked):
        provider.request_bytes("economic_calendar", get_calendar, timeout=1)

    with provider.diagnostic_readonly_get_scope():
        assert provider._diagnostic_get_allowed("twelve_data", get_td)
        assert provider._diagnostic_get_allowed("economic_calendar", get_calendar)
        assert not provider._diagnostic_get_allowed("twelve_data", post_td)
        assert not provider._diagnostic_get_allowed("gemini", get_gemini)
        assert not provider._diagnostic_get_allowed("twelve_data", wrong_host)
        assert not provider._diagnostic_get_allowed("twelve_data", wrong_path)
        with pytest.raises(SafetyGateBlocked):
            provider.request_json("twelve_data", post_td, timeout=1)
        with pytest.raises(SafetyGateBlocked):
            provider.request_json("gemini", get_gemini, timeout=1)

    assert not provider._diagnostic_get_allowed("twelve_data", get_td)
    with pytest.raises(SafetyGateBlocked):
        provider.request_json("twelve_data", get_td, timeout=1)


def test_signal_core_requires_all_five_timeframes(monkeypatch):
    from gold_bot import signal_core

    assert signal_core.analyze_gold_multi_candles({})["signal"] == "WAIT"


def test_signal_core_preserves_two_of_three_consensus(monkeypatch):
    from gold_bot import signal_core

    monkeypatch.setattr(signal_core, "check_candle_freshness", lambda rows, tf: (True, "fresh"))

    class Engine:
        calls = 0

        def __init__(self, ltf, htf):
            pass

        def evaluate_gold(self):
            Engine.calls += 1
            signal = "CALL" if Engine.calls <= 2 else "WAIT"
            return {"signal": signal, "confidence": 80, "notes": ["ok"]}

    monkeypatch.setattr(signal_core, "GoldUltraEngine", Engine)
    rows = [{"close": 1.0}]
    data = {key: rows for key in ("5min", "15min", "1h", "4h", "1day")}
    result = signal_core.analyze_gold_multi_candles(data)
    assert result["signal"] == "CALL"
    assert result["frames"]["5m"]["signal"] == "CALL"


def test_diagnostic_has_no_bot_or_side_effect_entrypoint_imports():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "telegram" not in imported
    assert "sqlite3" not in imported
    assert "broker" not in imported
    source = SCRIPT.read_text(encoding="utf-8")
    for forbidden in ("gold_bot.gold_bot", "run_polling", "send_message",
                      "auto_scanner_loop", "persist_signal", "place_order",
                      "analyze_market_with_gemini"):
        assert forbidden not in source


def test_diagnostic_report_never_claims_approved_direction(monkeypatch):
    module = load_tool()
    monkeypatch.setattr(module, "_environment", lambda: ({}, "dummy"))
    monkeypatch.setattr(module, "diagnostic_readonly_get_scope", lambda: __import__("contextlib").nullcontext())
    monkeypatch.setattr(module, "_fetch_candles", lambda interval, key: [{"close": 1.0}])
    monkeypatch.setattr(module, "_fetch_calendar", lambda: [])
    monkeypatch.setattr(module, "check_gold_news_status",
                        lambda mins: {"available": True, "danger": False, "message": "safe"})
    monkeypatch.setattr(module, "analyze_gold_multi_candles",
                        lambda candles: {"signal": "CALL", "reason": "test", "frames": {"5m": {"signal": "CALL"}}})
    monkeypatch.setattr(module, "validate_risk_config", lambda symbols, *, environ=None: (True, "valid"))
    result = module.run_diagnostic()
    assert result["technical_candidate"] == "CALL"
    assert result["final_decision"] == "WAIT"
    assert result["daily_risk_history"].startswith("NOT_READ")



def test_diagnostic_reports_sanitized_twelve_data_http_status(monkeypatch):
    module = load_tool()
    monkeypatch.setattr(
        module, "request_json",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            urllib.error.HTTPError(
                "https://api.twelvedata.com/time_series?apikey=SECRET",
                401, "unauthorized", {}, io.BytesIO(b"SECRET"),
            )
        ),
    )
    with pytest.raises(module.DiagnosticError, match="Twelve Data HTTP 401"):
        module._fetch_candles("5min", "SECRET")


def test_diagnostic_reports_sanitized_calendar_http_status(monkeypatch):
    module = load_tool()
    monkeypatch.setattr(
        module, "request_json_data",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            urllib.error.HTTPError(
                "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
                503, "unavailable", {}, io.BytesIO(b"provider detail"),
            )
        ),
    )
    with pytest.raises(module.DiagnosticError, match="Economic calendar HTTP 503"):
        module._fetch_calendar()


def test_gold_risk_costs_supports_legacy_key_in_unified_mode(monkeypatch):
    import json
    from gold_bot import risk_engine

    costs = json.dumps({
        "XAU/USD": {"spread_price": 0.25, "commission_bps_round_turn": 0.0}
    })
    monkeypatch.setattr(
        risk_engine, "_ENGINE_ENV",
        {"ZAQORA_UNIFIED_MODE": "1", "RISK_COSTS_JSON": costs},
    )
    assert risk_engine.validate_risk_config(("XAU/USD",)) == (
        True, "risk configuration valid"
    )


def test_gold_scoped_risk_costs_take_precedence_over_legacy_key(monkeypatch):
    from gold_bot import risk_engine

    valid = '{"XAU/USD":{"spread_price":0.25,"commission_bps_round_turn":0}}'
    invalid = '{"XAU/USD":{"spread_price":-1,"commission_bps_round_turn":0}}'
    monkeypatch.setattr(
        risk_engine, "_ENGINE_ENV",
        {
            "ZAQORA_UNIFIED_MODE": "1",
            "GOLD_RISK_COSTS_JSON": invalid,
            "RISK_COSTS_JSON": valid,
        },
    )
    assert risk_engine.validate_risk_config(("XAU/USD",))[0] is False



def test_diagnostic_risk_validation_uses_gold_dotenv_snapshot(monkeypatch):
    module = load_tool()
    from types import SimpleNamespace

    expected = {
        "ZAQORA_UNIFIED_MODE": "1",
        "GOLD_RISK_COSTS_JSON": '{"XAU/USD":{"spread_price":0.25,"commission_bps_round_turn":0}}',
    }
    monkeypatch.setattr(module, "_environment", lambda: ({}, "dummy"))
    monkeypatch.setattr(module, "diagnostic_readonly_get_scope", lambda: __import__("contextlib").nullcontext())
    monkeypatch.setattr(module, "_fetch_candles", lambda interval, key: [{"close": 1.0}])
    monkeypatch.setattr(module, "_fetch_calendar", lambda: [])
    monkeypatch.setattr(module, "check_gold_news_status",
                        lambda mins: {"available": True, "danger": False, "message": "safe"})
    monkeypatch.setattr(module, "analyze_gold_multi_candles",
                        lambda candles: {"signal": "WAIT", "reason": "test", "frames": {}})
    monkeypatch.setattr(module, "load_engine_config",
                        lambda name, base: SimpleNamespace(values=expected))
    captured = {}
    def validate(symbols, *, environ=None):
        captured["symbols"] = symbols
        captured["environ"] = environ
        return True, "risk configuration valid"
    monkeypatch.setattr(module, "validate_risk_config", validate)

    result = module.run_diagnostic()
    assert captured["symbols"] == ("XAU/USD",)
    assert captured["environ"] is expected
    assert result["risk_config_valid"] is True
    assert result["risk_config_source"].startswith("gold_bot/.env")


def test_risk_validation_can_use_explicit_snapshot_instead_of_runtime_environment(monkeypatch):
    from gold_bot import risk_engine

    monkeypatch.setattr(
        risk_engine, "_ENGINE_ENV",
        {"ZAQORA_UNIFIED_MODE": "1", "GOLD_RISK_COSTS_JSON": "{malformed"},
    )
    dotenv_snapshot = {
        "ZAQORA_UNIFIED_MODE": "1",
        "GOLD_RISK_COSTS_JSON": '{"XAU/USD":{"spread_price":0.25,"commission_bps_round_turn":0}}',
    }
    assert risk_engine.validate_risk_config(
        ("XAU/USD",), environ=dotenv_snapshot
    ) == (True, "risk configuration valid")
