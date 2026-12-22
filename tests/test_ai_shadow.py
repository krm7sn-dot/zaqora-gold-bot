import importlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def load_validator(bot, name):
    # Import through the package so internal sibling imports resolve exactly
    # as they do in the unified application.
    module = importlib.import_module(f"{bot}.ai_validator")
    # These tests exercise standalone runtime environment reads. Reload so a
    # prior unified-engine import scope cannot leak its immutable snapshot.
    return importlib.reload(module)


def set_shadow_enabled(monkeypatch, enabled):
    """Set both legacy and engine-scoped switches for standalone tests."""
    # Explicitly override dotenv-loaded values in both engine snapshots.
    value = "1" if enabled else "0"
    for prefix in ("GOLD", "QAWI"):
        monkeypatch.setenv(f"{prefix}_AI_SHADOW_ENABLED", value)


def set_shadow_audit_path(monkeypatch, path):
    """Override audit destinations even when engine dotenv files define them."""
    for prefix in ("GOLD", "QAWI"):
        monkeypatch.setenv(f"{prefix}_AI_SHADOW_AUDIT_PATH", str(path))


def mock_provider_request(monkeypatch, module, fake_urlopen):
    """Mock the transport at the coordinator's call boundary."""
    def request_json(provider, request, *, timeout):
        assert provider == "gemini"
        response = fake_urlopen(request, timeout=timeout)
        with response:
            return json.loads(response.read().decode("utf-8"))
    monkeypatch.setattr(module, "request_json", request_json)

class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        payload = json.dumps(self.payload).encode("utf-8")
        return payload if size < 0 else payload[:size]


def test_shadow_mode_is_off_by_default_and_preserves_signal(monkeypatch, tmp_path):
    monkeypatch.delenv("AI_SHADOW_ENABLED", raising=False)
    set_shadow_enabled(monkeypatch, False)
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("AI_SHADOW_AUDIT_PATH", str(tmp_path / "audit.log"))
    for bot in ("gold_bot", "qawi_bot"):
        module = load_validator(bot, f"{bot}_shadow_off")
        monkeypatch.setattr(module.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network called")))
        assert module.verify_signal_with_gemini("EUR/USD", "5m", "CALL", "market context") == "CALL"
        assert module.verify_signal_with_gemini("EUR/USD", "5m", "PUT", "market context") == "PUT"
        assert module.verify_signal_with_gemini("EUR/USD", "5m", "UNKNOWN", "") == "WAIT"
        assert not (tmp_path / "audit.log").exists()


def test_missing_key_fails_open_to_original_direction_and_audits(monkeypatch, tmp_path):
    monkeypatch.setenv("AI_SHADOW_ENABLED", "1")
    set_shadow_enabled(monkeypatch, True)
    monkeypatch.setenv("GEMINI_API_KEY", "")
    audit = tmp_path / "missing-key.log"
    monkeypatch.setenv("AI_SHADOW_AUDIT_PATH", str(audit))
    set_shadow_audit_path(monkeypatch, audit)
    module = load_validator("gold_bot", "gold_missing_key")
    assert module.verify_signal_with_gemini("XAU/USD", "5m", "CALL", "context") == "CALL"
    record = json.loads(audit.read_text().splitlines()[0])
    assert record["status"] == "unavailable"
    assert record["reason"] == "missing_api_key"


def test_gemini_shadow_result_is_audited_but_never_changes_direction(monkeypatch, tmp_path):
    monkeypatch.setenv("UNIFIED_DRY_RUN", "0")
    monkeypatch.setenv("AI_SHADOW_ENABLED", "1")
    set_shadow_enabled(monkeypatch, True)
    monkeypatch.setenv("GEMINI_API_KEY", "unit-test-key")
    audit = tmp_path / "success.log"
    monkeypatch.setenv("AI_SHADOW_AUDIT_PATH", str(audit))
    set_shadow_audit_path(monkeypatch, audit)
    payload = {"candidates": [{"content": {"parts": [{"text": json.dumps({
        "verdict": "contradicts", "confidence": 91, "rationale": "Momentum conflicts with the existing direction."
    })}]}}]}
    for bot in ("gold_bot", "qawi_bot"):
        module = load_validator(bot, f"{bot}_shadow_success")
        seen = {}

        def fake_urlopen(request, timeout):
            seen["timeout"] = timeout
            seen["headers"] = dict(request.header_items())
            seen["body"] = json.loads(request.data.decode())
            return FakeResponse(payload)

        mock_provider_request(monkeypatch, module, fake_urlopen)
        original = "CALL" if bot == "gold_bot" else "PUT"
        assert module.verify_signal_with_gemini("EUR/USD", "15m", original, "clean market context") == original
        assert seen["timeout"] == 8
        assert seen["headers"]["X-goog-api-key"] == "unit-test-key"
        prompt = seen["body"]["contents"][0]["parts"][0]["text"]
        assert "clean market context" in prompt
        assert "unit-test-key" not in prompt
        record = json.loads(audit.read_text().splitlines()[-1])
        assert record["status"] == "completed"
        assert record["verdict"] == "contradicts"
        assert record["signal"] == original


def test_malformed_provider_response_and_timeout_preserve_direction(monkeypatch, tmp_path):
    monkeypatch.setenv("UNIFIED_DRY_RUN", "0")
    import urllib.error

    monkeypatch.setenv("AI_SHADOW_ENABLED", "1")
    set_shadow_enabled(monkeypatch, True)
    monkeypatch.setenv("GEMINI_API_KEY", "unit-test-key")
    audit = tmp_path / "failures.log"
    monkeypatch.setenv("AI_SHADOW_AUDIT_PATH", str(audit))
    set_shadow_audit_path(monkeypatch, audit)
    module = load_validator("qawi_bot", "qawi_shadow_failures")
    mock_provider_request(monkeypatch, module, lambda request, timeout: FakeResponse({"candidates": []}))
    assert module.verify_signal_with_gemini("EUR/USD", "1m", "CALL", "ctx") == "CALL"
    mock_provider_request(monkeypatch, module, lambda request, timeout: (_ for _ in ()).throw(urllib.error.URLError("private-url")))
    assert module.verify_signal_with_gemini("EUR/USD", "1m", "PUT", "ctx") == "PUT"
    records = [json.loads(line) for line in audit.read_text().splitlines()]
    assert [row["status"] for row in records] == ["invalid_response", "unavailable"]
    assert "private-url" not in audit.read_text()


def _market_ai_payload():
    return {
        "market_regime": "trending",
        "directional_bias": "bullish",
        "signal_assessment": "supports",
        "confidence": 78,
        "event_risk": "low",
        "key_drivers": ["EMA20 above EMA50"],
        "bullish_scenario": "Price holds above support.",
        "bearish_scenario": "Price breaks below support.",
        "invalidation_condition": "Close below support.",
        "summary": "Trend structure supports the current signal.",
    }


def test_new_market_analyzer_shadow_contract(monkeypatch, tmp_path):
    monkeypatch.delenv("AI_SHADOW_ENABLED", raising=False)
    set_shadow_enabled(monkeypatch, False)
    monkeypatch.setenv("GEMINI_API_KEY", "")
    audit = tmp_path / "new-analyzer-off.log"
    monkeypatch.setenv("AI_SHADOW_AUDIT_PATH", str(audit))
    set_shadow_audit_path(monkeypatch, audit)

    for bot in ("gold_bot", "qawi_bot"):
        module = load_validator(bot, f"{bot}_new_analyzer_off")
        monkeypatch.setattr(
            module.urllib.request,
            "urlopen",
            lambda *a, **k: (_ for _ in ()).throw(
                AssertionError("network called while shadow is off")
            ),
        )
        assert module.analyze_market_with_gemini(
            "EUR/USD", "5m", "CALL", {}
        ) is None

    assert not audit.exists()


def test_new_market_analyzer_missing_key_audits(monkeypatch, tmp_path):
    monkeypatch.setenv("AI_SHADOW_ENABLED", "1")
    set_shadow_enabled(monkeypatch, True)
    monkeypatch.setenv("GEMINI_API_KEY", "")
    audit = tmp_path / "new-analyzer-missing-key.log"
    monkeypatch.setenv("AI_SHADOW_AUDIT_PATH", str(audit))
    set_shadow_audit_path(monkeypatch, audit)

    for bot in ("gold_bot", "qawi_bot"):
        module = load_validator(bot, f"{bot}_new_analyzer_missing")
        assert module.analyze_market_with_gemini(
            "XAU/USD", "5m", "CALL", {}
        ) is None

    records = [json.loads(line) for line in audit.read_text().splitlines()]
    assert len(records) == 2
    assert all(row["status"] == "unavailable" for row in records)
    assert all(row["reason"] == "missing_api_key" for row in records)


def test_new_market_analyzer_valid_response(monkeypatch, tmp_path):
    monkeypatch.setenv("UNIFIED_DRY_RUN", "0")
    monkeypatch.setenv("AI_SHADOW_ENABLED", "1")
    set_shadow_enabled(monkeypatch, True)
    monkeypatch.setenv("GEMINI_API_KEY", "unit-test-key")
    audit = tmp_path / "new-analyzer-success.log"
    monkeypatch.setenv("AI_SHADOW_AUDIT_PATH", str(audit))
    set_shadow_audit_path(monkeypatch, audit)

    response = {
        "candidates": [{
            "content": {
                "parts": [{"text": json.dumps(_market_ai_payload())}]
            }
        }]
    }

    for bot, signal in (("gold_bot", "CALL"), ("qawi_bot", "PUT")):
        module = load_validator(bot, f"{bot}_new_analyzer_success")
        seen = {}

        def fake_urlopen(request, timeout):
            seen["timeout"] = timeout
            seen["headers"] = dict(request.header_items())
            seen["body"] = json.loads(request.data.decode())
            return FakeResponse(response)

        mock_provider_request(monkeypatch, module, fake_urlopen)

        result = module.analyze_market_with_gemini(
            "EUR/USD", "15m", signal, {"test": "snapshot"}
        )

        assert result is not None
        assert result["signal_assessment"] == "supports"
        assert result["confidence"] == 78
        assert seen["timeout"] == 8
        assert seen["headers"]["X-goog-api-key"] == "unit-test-key"
        assert seen["body"]["generationConfig"]["responseMimeType"] == "application/json"
        assert signal in ("CALL", "PUT")

    records = [json.loads(line) for line in audit.read_text().splitlines()]
    assert len(records) == 2
    assert all(row["status"] == "completed" for row in records)
    assert [row["signal"] for row in records] == ["CALL", "PUT"]


def test_new_market_analyzer_invalid_response_and_network_failure(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("UNIFIED_DRY_RUN", "0")
    import urllib.error

    monkeypatch.setenv("AI_SHADOW_ENABLED", "1")
    set_shadow_enabled(monkeypatch, True)
    monkeypatch.setenv("GEMINI_API_KEY", "unit-test-key")
    audit = tmp_path / "new-analyzer-failures.log"
    monkeypatch.setenv("AI_SHADOW_AUDIT_PATH", str(audit))
    set_shadow_audit_path(monkeypatch, audit)

    module = load_validator("gold_bot", "gold_new_analyzer_failures")

    invalid_response = {
        "candidates": [{
            "content": {"parts": [{"text": json.dumps({"unexpected": "schema"})}]}
        }]
    }
    def fake_request_json(provider, request, *, timeout):
        assert provider == "gemini"
        assert timeout == 8
        return invalid_response

    monkeypatch.setattr(module, "request_json", fake_request_json)
    assert module.analyze_market_with_gemini(
        "XAU/USD", "5m", "CALL", {}
    ) is None

    monkeypatch.setattr(
        module,
        "_request_with_retries",
        lambda request: (_ for _ in ()).throw(TimeoutError("simulated timeout")),
    )
    assert module.analyze_market_with_gemini(
        "XAU/USD", "5m", "PUT", {}
    ) is None

    records = [json.loads(line) for line in audit.read_text().splitlines()]
    assert [row["status"] for row in records] == [
        "invalid_response", "unavailable"
    ]
    assert records[-1]["reason"] == "TimeoutError"
    assert "simulated timeout" not in audit.read_text()



def test_forex_market_ai_uses_qawi_setting_in_unified_mode(monkeypatch):
    import importlib

    monkeypatch.setenv("ZAQORA_UNIFIED_MODE", "1")
    monkeypatch.setenv("QAWI_AI_SHADOW_ENABLED", "1")
    monkeypatch.delenv("AI_SHADOW_ENABLED", raising=False)
    importlib.reload(importlib.import_module("qawi_bot.config"))
    importlib.reload(importlib.import_module("qawi_bot.ai_validator"))
    module = importlib.reload(importlib.import_module("qawi_bot.signal_bot"))
    monkeypatch.setattr(module, "ADMIN_COMMANDS_ONLY", False)
    calls = {}

    def fake_snapshot(**kwargs):
        calls["snapshot"] = kwargs
        return {"schema_version": 1}

    def fake_analyze(pair, timeframe, direction, snapshot):
        calls["analyze"] = (pair, timeframe, direction, snapshot)
        return {"signal_assessment": "supports"}

    monkeypatch.setattr(module, "build_market_snapshot", fake_snapshot)
    monkeypatch.setattr(module, "analyze_market_with_gemini", fake_analyze)

    result = module._run_forex_market_ai(
        "EUR/USD",
        "5min",
        "CALL",
        "technical note",
        {"timeframe": "5min", "ltf": [], "htf": [], "htf_timeframe": "4h"},
    )

    assert result["signal_assessment"] == "supports"
    assert result["trading_methodologies"] == {}
    assert result["news_headlines"] == []
    assert result["economic_events"] == []
    assert calls["analyze"][0:3] == ("EUR/USD", "5min", "CALL")
