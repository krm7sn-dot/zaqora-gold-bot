from types import SimpleNamespace

import pytest

from unified_bot.ctrader_readonly import (
    CTraderConfigurationError, CTraderReadOnlyConfig, canonical_symbol,
    select_symbol, trendbar_to_ohlcv, validate_bars,
)


def test_config_requires_demo_readonly_and_all_credentials():
    env = {
        "CTRADER_ENV": "demo", "CTRADER_READ_ONLY": "1",
        "CTRADER_CLIENT_ID": "app", "CTRADER_CLIENT_SECRET": "secret",
        "CTRADER_ACCESS_TOKEN": "access", "CTRADER_ACCOUNT_ID": "123",
    }
    assert CTraderReadOnlyConfig.from_env(env).account_id == 123
    with pytest.raises(CTraderConfigurationError):
        CTraderReadOnlyConfig.from_env({**env, "CTRADER_ENV": "live"})
    with pytest.raises(CTraderConfigurationError):
        CTraderReadOnlyConfig.from_env({**env, "CTRADER_READ_ONLY": "0"})


@pytest.mark.parametrize(("raw", "expected"), [
    ("XAUUSD", "XAUUSD"), ("XAU/USD", "XAUUSD"), ("GOLD", "XAUUSD"),
    ("EUR/USD", "EURUSD"), ("EURUSD", "EURUSD"), ("GBPUSD", None),
])
def test_symbol_aliases(raw, expected):
    assert canonical_symbol(raw) == expected


def test_symbol_lookup_must_be_unambiguous():
    one = SimpleNamespace(symbolName="EURUSD", symbolId=7)
    assert select_symbol([one], "EUR/USD") is one
    with pytest.raises(ValueError):
        select_symbol([one, SimpleNamespace(symbolName="EUR/USD", symbolId=8)], "EURUSD")


def test_trendbar_conversion_uses_relative_price_deltas_and_tick_volume():
    bar = SimpleNamespace(
        low=110000, deltaOpen=1000, deltaHigh=3000, deltaClose=2000,
        utcTimestampInMinutes=17900000, volume=456,
    )
    result = trendbar_to_ohlcv(bar, digits=5)
    assert result["open"] == 1.11
    assert result["high"] == 1.13
    assert result["low"] == 1.1
    assert result["close"] == 1.12
    assert result["volume"] == 456
    assert result["volume_source"] == "ctrader_tick_volume"


def test_validate_bars_rejects_short_duplicate_or_invalid_data():
    sample = {"datetime": "2026-12-20 00:00:00", "open": 1.1, "high": 1.2,
              "low": 1.0, "close": 1.1, "volume": 10}
    with pytest.raises(ValueError):
        validate_bars([sample], minimum=2)
    with pytest.raises(ValueError):
        validate_bars([sample, sample], minimum=2)
    bad = {**sample, "high": 0.9}
    with pytest.raises(ValueError):
        validate_bars([sample, {**bad, "datetime": "2026-12-20 01:00:00"}], minimum=2)


def test_protocol_error_details_include_type_code_description_and_redact_secrets():
    from tools.ctrader_readonly_diagnostics import protocol_error_details

    config = CTraderReadOnlyConfig(
        client_id="client-id-secret",
        client_secret="client-secret-value",
        access_token="access-token-value",
        account_id=123,
    )
    payload = SimpleNamespace(
        errorCode="ACCOUNT_NOT_AUTHORIZED",
        description="Rejected token access-token-value for client client-id-secret",
        maintenanceEndTimestamp=1790000000000,
    )
    details = protocol_error_details(payload, config)

    assert details["payloadType"] == "SimpleNamespace"
    assert details["errorCode"] == "ACCOUNT_NOT_AUTHORIZED"
    assert "[REDACTED]" in details["description"]
    assert "access-token-value" not in str(details)
    assert "client-id-secret" not in str(details)
    assert "client-secret-value" not in str(details)
    assert details["maintenanceEndTimestamp"] == 1790000000000


def test_account_auth_callback_rejects_proto_oa_error_response_with_safe_details():
    import json

    from tools.ctrader_readonly_diagnostics import _validate_auth_payload

    class ProtoOAAccountAuthRes:
        pass

    class ProtoOAErrorRes:
        errorCode = "ACCOUNT_NOT_AUTHORIZED"
        description = "Rejected access-token-value for client-id-secret"

    config = CTraderReadOnlyConfig(
        client_id="client-id-secret",
        client_secret="client-secret-value",
        access_token="access-token-value",
        account_id=123,
    )
    with pytest.raises(RuntimeError) as exc:
        _validate_auth_payload(
            ProtoOAErrorRes(),
            ProtoOAAccountAuthRes,
            (ProtoOAErrorRes,),
            config,
            "account-auth",
        )

    details = json.loads(str(exc.value))
    assert details["payloadType"] == "ProtoOAErrorRes"
    assert details["errorCode"] == "ACCOUNT_NOT_AUTHORIZED"
    assert "[REDACTED]" in details["description"]
    assert "access-token-value" not in str(details)
    assert "client-id-secret" not in str(details)
    assert "client-secret-value" not in str(details)


def test_protocol_error_details_handles_proto_oa_account_auth_error():
    from tools.ctrader_readonly_diagnostics import _is_protocol_error, protocol_error_details

    class ProtoOAErrorRes:
        errorCode = "INVALID_REQUEST"
        description = "Account authorization failed"

    payload = ProtoOAErrorRes()
    assert _is_protocol_error(payload, (ProtoOAErrorRes,))
    details = protocol_error_details(payload)
    assert details == {
        "payloadType": "ProtoOAErrorRes",
        "errorCode": "INVALID_REQUEST",
        "description": "Account authorization failed",
    }


from datetime import datetime, timezone
import json

from unified_bot.ctrader_readonly import (
    assess_history, classify_history_quality, persist_rotated_tokens, refresh_access_token,
)


def _bars_at(*timestamps):
    return [
        {"datetime": stamp, "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.1,
         "volume": 10, "volume_source": "ctrader_tick_volume"}
        for stamp in timestamps
    ]


def test_freshness_uses_candle_interval_start_and_close_time():
    bars = _bars_at("2026-12-21 10:00:00")
    now = datetime(2026, 12, 21, 10, 2, tzinfo=timezone.utc)
    result = assess_history(bars, "M1", now=now)
    assert result["status"] == "FRESH"
    assert result["expected_close_utc"] == "2026-12-21 10:01:00"
    assert result["age_seconds_after_close"] == 60


def test_freshness_classifies_stale_and_future_candles():
    stale = assess_history(
        _bars_at("2026-12-21 09:00:00"), "M1",
        now=datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc),
    )
    future = assess_history(
        _bars_at("2026-12-21 10:05:00"), "M1",
        now=datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc),
    )
    assert stale["status"] == "STALE"
    assert future["status"] == "FUTURE"


def test_weekend_status_is_explicitly_heuristic_and_can_be_disabled():
    bars = _bars_at("2026-12-18 20:00:00")
    sunday = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    assert assess_history(bars, "M1", now=sunday)["status"] == "MARKET_CLOSED"
    assert assess_history(
        bars, "M1", now=sunday, weekend_market_closed=False
    )["status"] == "STALE"


def test_history_reports_missing_intervals_and_requested_count_deficit():
    result = assess_history(
        _bars_at("2026-12-21 10:00:00", "2026-12-21 10:03:00"),
        "M1", now=datetime(2026, 12, 21, 10, 4, tzinfo=timezone.utc),
    )
    assert result["missing_bars"] == 2
    assert result["gap_count"] == 1
    assert result["gaps"][0]["missing_intervals"] == 2


def test_refresh_token_uses_spotware_endpoint_and_returns_rotated_pair():
    from contextlib import contextmanager

    config = CTraderReadOnlyConfig(
        client_id="client", client_secret="secret", access_token="old-access",
        refresh_token="old-refresh", account_id=123,
    )
    seen = {}

    class Response:
        def read(self):
            return json.dumps({
                "accessToken": "new-access", "refreshToken": "new-refresh",
                "expiresIn": 2628000, "errorCode": None,
            }).encode()

    @contextmanager
    def opener(request, timeout):
        seen["url"] = request.full_url
        seen["method"] = request.method
        seen["timeout"] = timeout
        yield Response()

    assert refresh_access_token(config, opener=opener) == (
        "new-access", "new-refresh", 2628000
    )
    assert "grant_type=refresh_token" in seen["url"]
    assert "old-refresh" in seen["url"]
    assert seen["method"] == "POST"
    assert seen["timeout"] == 15


def test_refresh_token_failure_does_not_expose_secret_values():
    config = CTraderReadOnlyConfig(
        client_id="client", client_secret="TOP-SECRET", access_token="old-access",
        refresh_token="old-refresh", account_id=123,
    )

    def opener(*args, **kwargs):
        raise OSError("TOP-SECRET old-refresh")

    with pytest.raises(RuntimeError) as exc:
        refresh_access_token(config, opener=opener)
    assert "TOP-SECRET" not in str(exc.value)
    assert "old-refresh" not in str(exc.value)


def test_rotated_tokens_are_atomically_persisted_without_touching_other_env_values(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "CTRADER_ACCESS_TOKEN=old-a\nCTRADER_REFRESH_TOKEN=old-r\nKEEP=value\n",
        encoding="utf-8",
    )
    assert persist_rotated_tokens(env_file, "new-a", "new-r")
    saved = env_file.read_text(encoding="utf-8")
    assert "CTRADER_ACCESS_TOKEN=new-a" in saved
    assert "CTRADER_REFRESH_TOKEN=new-r" in saved
    assert "KEEP=value" in saved



@pytest.mark.parametrize(
    ("received", "requested", "missing", "expected"),
    [
        (60, 60, 0, "COMPLETE"),
        (60, 60, 3, "GAPPED"),
        (59, 60, 0, "SHORT"),
        (19, 60, 0, "SHORT"),
        (59, 60, 3, "SHORT"),
    ],
)
def test_history_quality_classification(received, requested, missing, expected):
    assert classify_history_quality(
        received_count=received,
        requested_count=requested,
        missing_bars=missing,
        minimum=20,
    ) == expected


def test_history_quality_short_takes_precedence_over_gaps():
    assert classify_history_quality(
        received_count=18, requested_count=60, missing_bars=4, minimum=20
    ) == "SHORT"
