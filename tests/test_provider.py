import io
import json
import threading
import urllib.error
import urllib.request

import pytest

from unified_bot.provider import CircuitOpenError, ProviderCoordinator


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        payload = json.dumps(self.payload).encode()
        return payload if size < 0 else payload[:size]


def _request(url="https://provider.invalid/data"):
    return urllib.request.Request(url)


def test_provider_coordinator_deduplicates_identical_recent_requests(monkeypatch):
    calls = []
    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda request, timeout: (calls.append(request.full_url) or _Response({"ok": True})),
    )
    coordinator = ProviderCoordinator(min_interval=0, dedupe_ttl=10)
    first = coordinator.request_json("gemini", _request(), timeout=1)
    second = coordinator.request_json("gemini", _request(), timeout=1)
    assert first == second == {"ok": True}
    assert len(calls) == 1


def test_provider_coordinator_rate_limits_calls(monkeypatch):
    now = [0.0]
    sleeps = []

    def sleep(delay):
        sleeps.append(delay)
        now[0] += delay

    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: _Response({"ok": True}))
    coordinator = ProviderCoordinator(
        min_interval=2, dedupe_ttl=0, clock=lambda: now[0], sleeper=sleep,
    )
    coordinator.request_json("twelve_data", _request("https://provider.invalid/one"), timeout=1)
    coordinator.request_json("twelve_data", _request("https://provider.invalid/two"), timeout=1)
    assert sleeps == [2]


def test_provider_coordinator_opens_and_recovers_circuit(monkeypatch):
    now = [100.0]
    calls = []

    def fail(request, timeout):
        calls.append(request.full_url)
        raise OSError("provider unavailable")

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    coordinator = ProviderCoordinator(
        min_interval=0, failure_threshold=2, cooldown=10,
        clock=lambda: now[0], sleeper=lambda delay: None,
    )
    with pytest.raises(OSError):
        coordinator.request_json("gemini", _request("https://provider.invalid/a"), timeout=1)
    with pytest.raises(OSError):
        coordinator.request_json("gemini", _request("https://provider.invalid/b"), timeout=1)
    with pytest.raises(CircuitOpenError):
        coordinator.request_json("gemini", _request("https://provider.invalid/c"), timeout=1)
    assert len(calls) == 2

    now[0] += 11
    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: _Response({"recovered": True}))
    assert coordinator.request_json("gemini", _request("https://provider.invalid/d"), timeout=1) == {"recovered": True}


def test_provider_coordinator_does_not_share_dedupe_between_providers(monkeypatch):
    calls = []
    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda request, timeout: (calls.append(request.full_url) or _Response({"count": len(calls)})),
    )
    coordinator = ProviderCoordinator(min_interval=0, dedupe_ttl=10)
    assert coordinator.request_json("gemini", _request(), timeout=1) == {"count": 1}
    assert coordinator.request_json("twelve_data", _request(), timeout=1) == {"count": 2}
    assert len(calls) == 2


@pytest.mark.parametrize("provider", ["gemini", "twelve_data"])
def test_public_provider_boundary_blocks_network_in_dry_run(monkeypatch, provider):
    from unified_bot import provider as provider_module
    from unified_bot.safety import SafetyGateBlocked

    calls = []
    monkeypatch.setenv("UNIFIED_DRY_RUN", "1")
    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda *args, **kwargs: (calls.append(True) or _Response({"unexpected": True})),
    )
    with pytest.raises(SafetyGateBlocked):
        provider_module.request_json(provider, _request(), timeout=1)
    assert calls == []


@pytest.mark.parametrize(
    ("module_name", "prefix"),
    [("gold_bot.ai_validator", "GOLD"), ("qawi_bot.ai_validator", "QAWI")],
)
@pytest.mark.parametrize(("specific", "expected"), [("0", "0"), ("1", "1")])
def test_ai_shadow_engine_setting_matrix(monkeypatch, module_name, prefix, specific, expected):
    import importlib

    monkeypatch.setenv("ZAQORA_UNIFIED_MODE", "1")
    monkeypatch.setenv("AI_SHADOW_ENABLED", "1" if specific == "0" else "0")
    monkeypatch.setenv(f"{prefix}_AI_SHADOW_ENABLED", specific)
    module = importlib.reload(importlib.import_module(module_name))
    assert module._engine_setting("AI_SHADOW_ENABLED", "0") == expected


def test_provider_coordinator_keeps_different_auth_headers_separate(monkeypatch):
    calls = []
    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda request, timeout: (
            calls.append(request.get_header("X-goog-api-key"))
            or _Response({"key": request.get_header("X-goog-api-key")})
        ),
    )
    coordinator = ProviderCoordinator(min_interval=0, dedupe_ttl=10)
    first = urllib.request.Request(
        "https://provider.invalid/data", headers={"x-goog-api-key": "credential-a"}
    )
    second = urllib.request.Request(
        "https://provider.invalid/data", headers={"x-goog-api-key": "credential-b"}
    )
    assert coordinator.request_json("gemini", first, timeout=1) == {"key": "credential-a"}
    assert coordinator.request_json("gemini", second, timeout=1) == {"key": "credential-b"}
    assert calls == ["credential-a", "credential-b"]


@pytest.mark.parametrize(
    "module_name", ["gold_bot.ai_validator", "qawi_bot.ai_validator"]
)
def test_gemini_retry_wrapper_preserves_bounded_transient_retries(monkeypatch, module_name):
    import importlib
    import urllib.error

    module = importlib.import_module(module_name)
    # This unit test exercises retry policy with a mocked transport only.
    # Keep the production safety gate covered by its dedicated dry-run tests.
    monkeypatch.setattr(module.SafetyGate, "require_ai_provider", lambda: None)
    attempts = []

    def request_json(provider, request, *, timeout):
        attempts.append(provider)
        if len(attempts) < 3:
            raise urllib.error.URLError("temporary outage")
        return {"ok": True}

    sleeps = []
    monkeypatch.setattr(module, "request_json", request_json)
    monkeypatch.setattr(module.time, "sleep", sleeps.append)
    assert module._request_with_retries(_request()) == {"ok": True}
    assert attempts == ["gemini", "gemini", "gemini"]
    assert sleeps == [1, 2]


def test_provider_coordinator_does_not_trip_circuit_on_invalid_json(monkeypatch):
    class _InvalidResponse(_Response):
        def read(self, size=-1):
            payload = b"not-json"
            return payload if size < 0 else payload[:size]

    coordinator = ProviderCoordinator(
        min_interval=0, failure_threshold=1, cooldown=10, dedupe_ttl=10,
    )
    calls = []
    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda request, timeout: (calls.append(True) or _InvalidResponse({})),
    )
    with pytest.raises(json.JSONDecodeError):
        coordinator.request_json("gemini", _request(), timeout=1)

    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda request, timeout: (calls.append(True) or _Response({"recovered": True})),
    )
    assert coordinator.request_json("gemini", _request(), timeout=1) == {"recovered": True}
    assert len(calls) == 2


def test_provider_coordinator_cleans_inflight_after_base_exception(monkeypatch):
    calls = []

    def interrupt_once(request, timeout):
        calls.append(True)
        if len(calls) == 1:
            raise KeyboardInterrupt()
        return _Response({"recovered": True})

    coordinator = ProviderCoordinator(
        min_interval=0, failure_threshold=1, cooldown=10, dedupe_ttl=0,
    )
    monkeypatch.setattr(urllib.request, "urlopen", interrupt_once)
    with pytest.raises(KeyboardInterrupt):
        coordinator.request_json("gemini", _request(), timeout=1)

    assert coordinator.request_json("gemini", _request(), timeout=1) == {"recovered": True}
    assert len(calls) == 2


def test_provider_coordinator_deduplicates_raw_byte_responses(monkeypatch):
    calls = []
    body = b"<rss><channel><title>market</title></channel></rss>"
    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda request, timeout: (calls.append(request.full_url) or _BytesResponse(body)),
    )
    coordinator = ProviderCoordinator(min_interval=0, dedupe_ttl=10)
    first = coordinator.request_bytes("market_news", _request(), timeout=1)
    second = coordinator.request_bytes("market_news", _request(), timeout=1)
    assert first == second == body
    assert len(calls) == 1


class _BytesResponse(_Response):
    def __init__(self, payload):
        self.payload = payload

    def read(self, size=-1):
        return self.payload if size < 0 else self.payload[:size]


def test_public_external_provider_boundary_accepts_json_arrays_and_bytes(monkeypatch):
    from unified_bot import provider as provider_module

    calls = []
    monkeypatch.setattr(
        provider_module.SafetyGate, "require_external_access",
        lambda scope: calls.append(("gate", scope)),
    )
    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda request, timeout: _BytesResponse(b'[{"country":"USD"}]'),
    )
    request = _request()
    assert provider_module.request_json_data("forex_calendar", request, timeout=1) == [{"country": "USD"}]
    assert provider_module.request_bytes("market_news", request, timeout=1) == b'[{"country":"USD"}]'
    assert calls == [("gate", "external_http"), ("gate", "external_http")]


def test_public_external_provider_boundary_rejects_unknown_provider(monkeypatch):
    from unified_bot import provider as provider_module

    calls = []
    monkeypatch.setattr(
        provider_module.SafetyGate, "require_external_access",
        lambda scope: calls.append(scope),
    )
    with pytest.raises(ValueError):
        provider_module.request_bytes("unknown", _request(), timeout=1)
    assert calls == []


def test_arbitrary_json_boundary_does_not_cache_malformed_payload(monkeypatch):
    from unified_bot import provider as provider_module

    class _InvalidResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size=-1):
            payload = b"not-json"
            return payload if size < 0 else payload[:size]

    calls = []
    coordinator = ProviderCoordinator(min_interval=0, dedupe_ttl=10)
    monkeypatch.setattr(provider_module, "DEFAULT_PROVIDER_COORDINATOR", coordinator)
    monkeypatch.setenv("UNIFIED_DRY_RUN", "0")

    def transport(request, timeout):
        calls.append(request.full_url)
        if len(calls) == 1:
            return _InvalidResponse()
        return _Response({"recovered": True})

    monkeypatch.setattr(urllib.request, "urlopen", transport)
    request = _request("https://calendar.invalid/events")

    with pytest.raises(json.JSONDecodeError):
        provider_module.request_json_data("economic_calendar", request, timeout=1)

    state = coordinator._state("economic_calendar")
    assert state.cache == {}
    assert state.cache_bytes == 0

    assert provider_module.request_json_data(
        "economic_calendar", request, timeout=1
    ) == {"recovered": True}
    assert calls == ["https://calendar.invalid/events"] * 2


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_http_client_errors_do_not_open_provider_circuit(monkeypatch, status):
    calls = []

    def unauthorized(request, timeout):
        calls.append(request.full_url)
        raise urllib.error.HTTPError(
            request.full_url, status, "client error", {}, io.BytesIO(b"error")
        )

    coordinator = ProviderCoordinator(
        min_interval=0, failure_threshold=1, cooldown=10, dedupe_ttl=0,
    )
    monkeypatch.setattr(urllib.request, "urlopen", unauthorized)
    with pytest.raises(urllib.error.HTTPError):
        coordinator.request_json("twelve_data", _request("https://provider.invalid/bad"), timeout=1)

    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda request, timeout: (calls.append(request.full_url) or _Response({"ok": True})),
    )
    assert coordinator.request_json(
        "twelve_data", _request("https://provider.invalid/recovered"), timeout=1
    ) == {"ok": True}
    assert len(calls) == 2


@pytest.mark.parametrize("status", [408, 425, 429, 500, 502, 503, 504])
def test_transient_http_errors_open_provider_circuit(monkeypatch, status):
    calls = []

    def transient(request, timeout):
        calls.append(request.full_url)
        raise urllib.error.HTTPError(
            request.full_url, status, "temporary provider failure", {}, io.BytesIO(b"retry")
        )

    coordinator = ProviderCoordinator(
        min_interval=0, failure_threshold=1, cooldown=10, dedupe_ttl=0,
    )
    monkeypatch.setattr(urllib.request, "urlopen", transient)
    with pytest.raises(urllib.error.HTTPError):
        coordinator.request_json("twelve_data", _request("https://provider.invalid/fail"), timeout=1)
    with pytest.raises(CircuitOpenError):
        coordinator.request_json("twelve_data", _request("https://provider.invalid/blocked"), timeout=1)
    assert len(calls) == 1


def test_provider_cache_prunes_expired_entries_and_enforces_entry_and_byte_limits(monkeypatch):
    now = [0.0]
    calls = []
    body = b"1234"
    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda request, timeout: (calls.append(request.full_url) or _BytesResponse(body)),
    )
    coordinator = ProviderCoordinator(
        min_interval=0, dedupe_ttl=10,
        max_cache_entries=2, max_cache_bytes=8,
        clock=lambda: now[0], sleeper=lambda delay: None,
    )
    for suffix in ("a", "b", "c"):
        coordinator.request_bytes("market_news", _request(f"https://provider.invalid/{suffix}"), timeout=1)
    state = coordinator._state("market_news")
    assert len(state.cache) == 2
    assert state.cache_bytes == 8

    now[0] = 11.0
    coordinator.request_bytes("market_news", _request("https://provider.invalid/d"), timeout=1)
    assert len(state.cache) == 1
    assert state.cache_bytes == 4
    assert len(calls) == 4


def test_provider_response_size_is_bounded_and_oversized_payload_is_not_cached(monkeypatch):
    from unified_bot.provider import ProviderResponseTooLargeError

    calls = []
    coordinator = ProviderCoordinator(
        min_interval=0, failure_threshold=1, dedupe_ttl=10,
        max_response_bytes=8, max_cache_bytes=8,
    )
    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda request, timeout: (calls.append(True) or _BytesResponse(b"123456789")),
    )
    request = _request("https://provider.invalid/large")
    with pytest.raises(ProviderResponseTooLargeError):
        coordinator.request_bytes("market_news", request, timeout=1)
    state = coordinator._state("market_news")
    assert state.cache == {}
    assert state.cache_bytes == 0
    assert state.failures == 0

    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda request, timeout: (calls.append(True) or _BytesResponse(b"small")),
    )
    assert coordinator.request_bytes("market_news", request, timeout=1) == b"small"
    assert len(calls) == 2


def test_provider_cache_skips_payload_larger_than_cache_budget(monkeypatch):
    coordinator = ProviderCoordinator(
        min_interval=0, dedupe_ttl=10, max_response_bytes=16,
        max_cache_bytes=4,
    )
    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda request, timeout: _BytesResponse(b"12345"),
    )
    request = _request()
    assert coordinator.request_bytes("market_news", request, timeout=1) == b"12345"
    state = coordinator._state("market_news")
    assert state.cache == {}
    assert state.cache_bytes == 0


def test_provider_cache_ttl_is_checked_after_state_lock_wait(monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    now = [0.0]
    calls = []
    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda request, timeout: (calls.append(request.full_url) or _BytesResponse(b"fresh")),
    )
    coordinator = ProviderCoordinator(
        min_interval=0, dedupe_ttl=5,
        clock=lambda: now[0], sleeper=lambda delay: None,
    )
    request = _request("https://provider.invalid/ttl-lock")
    assert coordinator.request_bytes("market_news", request, timeout=1) == b"fresh"
    state = coordinator._state("market_news")
    key_ready = threading.Event()
    original_key = coordinator._request_key

    def signal_key_ready(item):
        key = original_key(item)
        key_ready.set()
        return key

    monkeypatch.setattr(coordinator, "_request_key", signal_key_ready)
    state.lock.acquire()
    released = False
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(coordinator.request_bytes, "market_news", request, timeout=1)
            assert key_ready.wait(timeout=5)
            now[0] = 6.0
            state.lock.release()
            released = True
            assert future.result(timeout=5) == b"fresh"
    finally:
        if not released:
            state.lock.release()
    assert len(calls) == 2
