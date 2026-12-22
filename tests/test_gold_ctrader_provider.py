from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import json
import urllib.request

import pytest

from gold_bot.ctrader_provider import (
    GOLD_TO_CTRADER_TIMEFRAME,
    CTraderConfigurationError,
    CTraderRuntimeConfig,
    fetch_ctrader_trendbars,
    map_gold_timeframe,
)
from gold_bot.provider import CircuitOpenError, ProviderCoordinator
from gold_bot.market_data_provider import (
    fetch_preferred_gold_candles,
    volume_profile_enabled,
)
from gold_bot.safety import SafetyGateBlocked, market_diagnostics_readonly_scope


@pytest.mark.parametrize(
    ("gold", "ctrader"),
    [
        ("1min", "M1"), ("5min", "M5"), ("15min", "M15"),
        ("30min", "M30"), ("1h", "H1"), ("4h", "H4"),
        ("1day", "D1"), ("1week", "W1"), ("1month", "MN1"),
    ],
)
def test_explicit_gold_to_ctrader_timeframe_mapping(gold, ctrader):
    assert map_gold_timeframe(gold) == ctrader


def _env(**extra):
    return {
        "UNIFIED_DRY_RUN": "0",
        "CTRADER_ENV": "demo",
        "CTRADER_READ_ONLY": "1",
        "CTRADER_CLIENT_ID": "client-id",
        "CTRADER_CLIENT_SECRET": "client-secret",
        "CTRADER_ACCESS_TOKEN": "access-token",
        "CTRADER_ACCOUNT_ID": "123456",
        "TD_API_KEY": "test-key",
        **extra,
    }


def _fresh_candles(timeframe="5min", count=12, *, offset_seconds=0, volume_source="unknown"):
    interval = {
        "1min": 60, "5min": 300, "15min": 900, "30min": 1800,
        "1h": 3600, "4h": 14400, "1day": 86400, "1week": 604800,
        "1month": 2592000,
    }[timeframe]
    now = datetime.now(timezone.utc) - timedelta(seconds=offset_seconds)
    latest_start = int(now.timestamp() // interval) * interval - interval
    result = []
    for index in range(count):
        stamp = datetime.fromtimestamp(
            latest_start - (count - index - 1) * interval, timezone.utc
        )
        result.append({
            "datetime": stamp.isoformat().replace("+00:00", "Z"),
            "open": 2600.0, "high": 2601.0, "low": 2599.0, "close": 2600.5,
            "volume": 500, "volume_source": volume_source,
        })
    return result


def test_config_requires_demo_readonly_and_does_not_require_refresh_token():
    config = CTraderRuntimeConfig.from_env(_env())
    assert config.account_id == 123456
    assert not hasattr(config, "refresh_token")
    with pytest.raises(CTraderConfigurationError):
        CTraderRuntimeConfig.from_env(_env(CTRADER_ENV="live"))
    with pytest.raises(CTraderConfigurationError):
        CTraderRuntimeConfig.from_env(_env(CTRADER_READ_ONLY="0"))


def test_fetch_ctrader_uses_guarded_provider_and_never_passes_refresh_token():
    captured = {}

    class Coordinator:
        def run(self, provider, operation):
            captured["provider"] = provider
            return operation()

    def worker(config, period, count):
        captured.update({
            "client_id": config.client_id, "period": period,
            "count": count, "has_refresh_token": hasattr(config, "refresh_token"),
        })
        return [{"datetime": "2026-12-21T00:00:00Z"}]

    result = fetch_ctrader_trendbars(
        "5min", 70, environ=_env(CTRADER_REFRESH_TOKEN="must-not-be-used"),
        coordinator=Coordinator(), worker=worker,
    )
    assert result[0]["datetime"] == "2026-12-21T00:00:00Z"
    assert captured == {
        "provider": "ctrader", "client_id": "client-id",
        "period": "M5", "count": 70, "has_refresh_token": False,
    }


def test_unified_dry_run_blocks_ctrader_before_worker_execution():
    called = []
    with pytest.raises(SafetyGateBlocked):
        fetch_ctrader_trendbars(
            "5min", 70, environ=_env(UNIFIED_DRY_RUN="1"),
            worker=lambda *args: called.append(True),
        )
    assert called == []


def test_ctrader_primary_success_skips_twelve_data_and_never_enables_volume_profile():
    calls = []
    primary = _fresh_candles(volume_source="ctrader_tick_volume")

    candles = fetch_preferred_gold_candles(
        "5min", 70, environ=_env(),
        ctrader_fetcher=lambda *args, **kwargs: (calls.append("ctrader") or primary),
        fallback_fetcher=lambda *args, **kwargs: (calls.append("twelve_data") or []),
    )

    assert calls == ["ctrader"]
    assert len(candles) == len(primary)
    assert {item["data_provider"] for item in candles} == {"ctrader"}
    assert {item["volume_source"] for item in candles} == {"ctrader_tick_volume"}
    assert all(item["volume"] == 0 for item in candles)
    assert volume_profile_enabled(candles) is False


def test_ctrader_failure_falls_back_to_complete_twelve_data_set_without_mixing():
    fallback_bars = _fresh_candles(volume_source="twelve_data")
    calls = []

    def fail_primary(*args, **kwargs):
        calls.append("ctrader")
        raise OSError("not connected")

    def fallback(*args, **kwargs):
        calls.append("twelve_data")
        return fallback_bars

    candles = fetch_preferred_gold_candles(
        "5min", 70, environ=_env(),
        ctrader_fetcher=fail_primary, fallback_fetcher=fallback,
    )

    assert calls == ["ctrader", "twelve_data"]
    assert len(candles) == len(fallback_bars)
    assert {item["data_provider"] for item in candles} == {"twelve_data"}
    assert {item["volume_source"] for item in candles} == {"twelve_data"}
    assert all(item["volume"] == 0 for item in candles)
    assert volume_profile_enabled(candles) is False


def test_short_ctrader_history_falls_back_to_sufficient_twelve_data_history():
    primary = _fresh_candles(count=20, volume_source="ctrader_tick_volume")
    fallback_bars = _fresh_candles(count=70, volume_source="twelve_data")
    calls = []

    candles = fetch_preferred_gold_candles(
        "5min", 70, environ=_env(), minimum_candles=62,
        ctrader_fetcher=lambda *args, **kwargs: (calls.append("ctrader") or primary),
        fallback_fetcher=lambda *args, **kwargs: (calls.append("twelve_data") or fallback_bars),
    )

    assert calls == ["ctrader", "twelve_data"]
    assert len(candles) == 70
    assert {item["data_provider"] for item in candles} == {"twelve_data"}


def test_short_primary_and_fallback_history_fail_closed():
    primary = _fresh_candles(count=20, volume_source="ctrader_tick_volume")
    fallback_bars = _fresh_candles(count=30, volume_source="twelve_data")

    candles = fetch_preferred_gold_candles(
        "5min", 70, environ=_env(), minimum_candles=62,
        ctrader_fetcher=lambda *args, **kwargs: primary,
        fallback_fetcher=lambda *args, **kwargs: fallback_bars,
    )

    assert candles == []


def test_htf_cache_refetches_when_cached_history_is_short_for_confirmation(monkeypatch):
    from gold_bot import gold_bot as gold_module

    now = 10_000.0
    cached = _fresh_candles("4h", count=10, volume_source="ctrader_tick_volume")
    refreshed = _fresh_candles("4h", count=20, volume_source="ctrader_tick_volume")
    monkeypatch.setitem(
        gold_module._HTF_CACHE, "4h", {"ts": now - 5, "candles": cached}
    )
    calls = []

    def fetch(timeframe, outputsize, *, minimum_candles):
        calls.append((timeframe, outputsize, minimum_candles))
        return refreshed

    monkeypatch.setattr(gold_module, "fetch_gold_candles", fetch)
    result = gold_module.get_htf_gold("4h", now, minimum_candles=20)

    assert result is refreshed
    assert calls == [("4h", 60, 20)]


def test_htf_cache_does_not_return_short_history_when_refetch_fails(monkeypatch):
    from gold_bot import gold_bot as gold_module

    now = 10_000.0
    cached = _fresh_candles("4h", count=10, volume_source="ctrader_tick_volume")
    monkeypatch.setitem(
        gold_module._HTF_CACHE, "4h", {"ts": now - 5, "candles": cached}
    )
    calls = []

    def fetch(timeframe, outputsize, *, minimum_candles):
        calls.append(minimum_candles)
        return []

    monkeypatch.setattr(gold_module, "fetch_gold_candles", fetch)
    result = gold_module.get_htf_gold("4h", now, minimum_candles=20)

    assert calls == [20]
    assert result == []


def test_stale_ctrader_primary_is_rejected_before_fallback():
    stale = _fresh_candles(offset_seconds=4 * 3600, volume_source="ctrader_tick_volume")
    fallback_bars = _fresh_candles(volume_source="twelve_data")
    calls = []

    candles = fetch_preferred_gold_candles(
        "5min", 70, environ=_env(),
        ctrader_fetcher=lambda *args, **kwargs: (calls.append("ctrader") or stale),
        fallback_fetcher=lambda *args, **kwargs: (calls.append("twelve_data") or fallback_bars),
    )

    assert calls == ["ctrader", "twelve_data"]
    assert candles
    assert {item["data_provider"] for item in candles} == {"twelve_data"}


def test_stale_twelve_data_fallback_and_failed_primary_return_empty_wait_data():
    stale = _fresh_candles(offset_seconds=4 * 3600, volume_source="twelve_data")
    candles = fetch_preferred_gold_candles(
        "5min", 70, environ=_env(),
        ctrader_fetcher=lambda *args, **kwargs: (_ for _ in ()).throw(OSError("offline")),
        fallback_fetcher=lambda *args, **kwargs: stale,
    )
    assert candles == []


def test_both_providers_failing_returns_empty_list_for_caller_wait():
    candles = fetch_preferred_gold_candles(
        "5min", 70, environ=_env(),
        ctrader_fetcher=lambda *args, **kwargs: (_ for _ in ()).throw(OSError("offline")),
        fallback_fetcher=lambda *args, **kwargs: (_ for _ in ()).throw(TimeoutError("offline")),
    )
    assert candles == []


def test_admin_commands_only_does_not_call_any_provider():
    calls = []
    candles = fetch_preferred_gold_candles(
        "5min", 70, environ=_env(), admin_commands_only=True,
        ctrader_fetcher=lambda *args, **kwargs: calls.append("ctrader"),
        fallback_fetcher=lambda *args, **kwargs: calls.append("twelve_data"),
    )
    assert candles == []
    assert calls == []


def test_ctrader_worker_serializes_only_required_credentials_and_no_refresh_token(monkeypatch):
    from gold_bot import ctrader_provider

    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["payload"] = json.loads(kwargs["input"])
        captured["timeout"] = kwargs["timeout"]
        captured["environment"] = kwargs["env"]
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"ok": True, "bars": [{"datetime": "2026-12-21T00:00:00Z"}]}),
        )

    monkeypatch.setattr(ctrader_provider.subprocess, "run", fake_run)
    bars = ctrader_provider._run_worker(
        CTraderRuntimeConfig.from_env(_env()),
        "M5",
        70,
    )

    assert bars[0]["datetime"] == "2026-12-21T00:00:00Z"
    assert captured["payload"]["config"] == {
        "client_id": "client-id",
        "client_secret": "client-secret",
        "access_token": "access-token",
        "account_id": 123456,
    }
    assert "refresh_token" not in captured["payload"]["config"]
    assert captured["timeout"] == 35.0
    assert "CTRADER_REFRESH_TOKEN" not in captured["environment"]
    assert "GOLD_BOT_TOKEN" not in captured["environment"]
    assert captured["command"][-2:] == ["gold_bot.ctrader_provider", "--worker"]


def test_ctrader_provider_coordinator_opens_circuit_for_transport_failures():
    coordinator = ProviderCoordinator(
        min_interval=0, failure_threshold=1, cooldown=10, dedupe_ttl=0,
    )
    with pytest.raises(OSError):
        coordinator.run("ctrader", lambda: (_ for _ in ()).throw(OSError("offline")))
    with pytest.raises(CircuitOpenError):
        coordinator.run("ctrader", lambda: {"unexpected": True})


def test_unified_dry_run_blocks_both_primary_and_fallback_without_network(monkeypatch):
    calls = []
    monkeypatch.setenv("UNIFIED_DRY_RUN", "1")
    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda *args, **kwargs: (calls.append(True) or None),
    )

    with pytest.raises(SafetyGateBlocked):
        fetch_preferred_gold_candles(
            "5min", 70,
            environ=_env(UNIFIED_DRY_RUN="1"),
        )

    assert calls == []


def test_analysis_returns_wait_when_both_market_data_sources_fail(monkeypatch):
    from gold_bot import gold_bot

    monkeypatch.setattr(gold_bot, "_admin_commands_only", lambda: False)
    monkeypatch.setattr(gold_bot, "fetch_gold_candles", lambda *args, **kwargs: [])
    gold_bot._CACHE.clear()

    signal, report = gold_bot.analyze_gold("5m")

    assert signal == "WAIT"
    assert "تعذر جلب بيانات" in report


def test_gold_environment_snapshot_blocks_fallback_even_if_process_env_allows_it(monkeypatch):
    calls = []
    monkeypatch.setenv("UNIFIED_DRY_RUN", "0")
    monkeypatch.setattr(
        urllib.request, "urlopen",
        lambda *args, **kwargs: (calls.append(True) or None),
    )

    with pytest.raises(SafetyGateBlocked):
        fetch_preferred_gold_candles(
            "5min", 70,
            environ=_env(UNIFIED_DRY_RUN="1"),
            ctrader_fetcher=lambda *args, **kwargs: (_ for _ in ()).throw(OSError("primary unavailable")),
        )

    assert calls == []



def test_diagnostics_scope_allows_only_readonly_demo_ctrader_under_dry_run():
    env = _env(UNIFIED_DRY_RUN="1")
    calls = []

    class Coordinator:
        def run(self, provider, operation):
            calls.append(provider)
            return operation()

    def worker(config, period, count):
        calls.append((config.account_id, period, count))
        return [{"datetime": "2026-12-22T00:00:00Z"}]

    with market_diagnostics_readonly_scope():
        result = fetch_ctrader_trendbars(
            "5min", 20, environ=env, coordinator=Coordinator(), worker=worker,
        )

    assert result == [{"datetime": "2026-12-22T00:00:00Z"}]
    assert calls == ["ctrader", (123456, "M5", 20)]

    # The same provider remains blocked as soon as the diagnostics context exits.
    with pytest.raises(SafetyGateBlocked):
        fetch_ctrader_trendbars(
            "5min", 20, environ=env,
            coordinator=Coordinator(), worker=worker,
        )

def test_unexpected_primary_programming_error_is_not_converted_to_fallback():
    calls = []

    def primary(*args, **kwargs):
        raise RuntimeError("bug in primary adapter")

    def fallback(*args, **kwargs):
        calls.append("fallback")
        return _fresh_candles(volume_source="twelve_data")

    with pytest.raises(RuntimeError, match="bug in primary adapter"):
        fetch_preferred_gold_candles(
            "5min", 70, environ=_env(),
            ctrader_fetcher=primary, fallback_fetcher=fallback,
        )
    assert calls == []


def test_safety_gate_block_from_primary_is_never_swallowed():
    calls = []

    def primary(*args, **kwargs):
        raise SafetyGateBlocked("dry run")

    with pytest.raises(SafetyGateBlocked):
        fetch_preferred_gold_candles(
            "5min", 70, environ=_env(),
            ctrader_fetcher=primary,
            fallback_fetcher=lambda *args, **kwargs: calls.append("fallback"),
        )
    assert calls == []


def test_unexpected_fallback_programming_error_is_not_converted_to_empty_data():
    def primary(*args, **kwargs):
        raise OSError("cTrader unavailable")

    def fallback(*args, **kwargs):
        raise RuntimeError("bug in Twelve Data adapter")

    with pytest.raises(RuntimeError, match="bug in Twelve Data adapter"):
        fetch_preferred_gold_candles(
            "5min", 70, environ=_env(),
            ctrader_fetcher=primary, fallback_fetcher=fallback,
        )


def test_safety_gate_block_from_fallback_is_never_swallowed():
    def primary(*args, **kwargs):
        raise OSError("cTrader unavailable")

    def fallback(*args, **kwargs):
        raise SafetyGateBlocked("dry run")

    with pytest.raises(SafetyGateBlocked):
        fetch_preferred_gold_candles(
            "5min", 70, environ=_env(),
            ctrader_fetcher=primary, fallback_fetcher=fallback,
        )
