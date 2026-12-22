import importlib
import urllib.error
import urllib.request


def _request():
    return urllib.request.Request("https://provider.invalid/data")


def test_gold_gemini_retry_wrapper_preserves_bounded_transient_retries(monkeypatch):
    module = importlib.import_module("gold_bot.ai_validator")
    attempts = []

    def request_json(provider, request, *, timeout):
        attempts.append(provider)
        if len(attempts) < 3:
            raise urllib.error.URLError("temporary outage")
        return {"ok": True}

    sleeps = []
    # Isolate the retry wrapper from the provider boundary. Provider safety
    # enforcement is tested independently in tests/test_gold_provider.py.
    monkeypatch.setattr(module, "request_json", request_json)
    monkeypatch.setattr(module.time, "sleep", sleeps.append)
    assert module._request_with_retries(_request()) == {"ok": True}
    assert attempts == ["gemini", "gemini", "gemini"]
    assert sleeps == [1, 2]
