"""Gold candle routing: cTrader Primary, Twelve Data Fallback, fail closed."""
from __future__ import annotations

import logging
import urllib.parse
import urllib.request
from typing import Mapping

from gold_bot.config import current_engine_environment
from gold_bot.ctrader_provider import (
    CTraderConfigurationError, CTraderTransportError, fetch_ctrader_trendbars,
)
from gold_bot.market_data import normalize_candles, CandleNormalizationError
from gold_bot.provider import (
    CircuitOpenError, ProviderResponseTooLargeError,
    provider_environment_scope, request_json,
)
from gold_bot.safety import SafetyGateBlocked
from gold_bot.risk_engine import check_candle_freshness
import json
import urllib.error


class CandleProviderRejected(ValueError):
    """Provider candles failed normalization, quality, or freshness checks."""


def _is_expected_provider_failure(error: Exception, *, fallback: bool = False) -> bool:
    """Limit provider switching to known transport, config, and candle failures."""
    if isinstance(error, SafetyGateBlocked):
        return False
    expected = (
        CTraderConfigurationError,
        CTraderTransportError,
        CandleProviderRejected,
        CircuitOpenError,
        ProviderResponseTooLargeError,
        urllib.error.URLError,
        OSError,
        TimeoutError,
    )
    if isinstance(error, expected):
        return True
    if fallback and isinstance(error, json.JSONDecodeError):
        return True
    return (
        fallback
        and isinstance(error, ValueError)
        and str(error).startswith("Twelve Data")
    )


def _safe_reason(error: Exception) -> str:
    """Expose only locally-authored safe reasons; never stringify transports."""
    if isinstance(error, (CandleProviderRejected, CTraderConfigurationError, CTraderTransportError)):
        return str(error)[:180]
    if isinstance(error, ValueError) and str(error).startswith("Twelve Data"):
        return str(error)[:180]
    return type(error).__name__


def _normalize_and_check(
    raw: list[dict],
    timeframe: str,
    *,
    now: float | None = None,
    minimum_candles: int = 10,
) -> list[dict]:
    try:
        candles = normalize_candles(raw, timeframe, now=now)
    except CandleNormalizationError as exc:
        raise CandleProviderRejected(f"candle normalization failed: {exc}") from None
    if len(candles) < minimum_candles:
        raise CandleProviderRejected(
            f"insufficient closed candles ({len(candles)}; need {minimum_candles})."
        )
    fresh, reason = check_candle_freshness(candles, timeframe, now=now)
    if not fresh:
        raise CandleProviderRejected(reason)
    return candles


def _fetch_twelve_data(timeframe: str, outputsize: int, *, environ: Mapping[str, str]) -> list[dict]:
    api_key = str(environ.get("TD_API_KEY") or environ.get("TWELVE_DATA_API_KEY") or "").strip()
    if not api_key:
        raise ValueError("Twelve Data fallback key is not configured.")
    query = urllib.parse.urlencode({
        "symbol": "XAU/USD",
        "interval": timeframe,
        "outputsize": int(outputsize),
        "apikey": api_key,
        "timezone": "Asia/Baghdad",
    })
    request = urllib.request.Request(
        "https://api.twelvedata.com/time_series?" + query,
        headers={"User-Agent": "Zaqora-Gold/read-only-market-data"},
    )
    with provider_environment_scope(environ):
        payload = request_json("twelve_data", request, timeout=10)
    values = payload.get("values") if isinstance(payload, dict) else None
    if not isinstance(values, list) or len(values) < 10:
        raise ValueError("Twelve Data returned fewer than 10 candles.")
    # The feed is deliberately marked non-real-volume. normalize_candles
    # preserves the provenance but zeros its volume for Volume Profile safety.
    return [{**item, "volume_source": "twelve_data"} for item in values if isinstance(item, dict)]


def volume_profile_enabled(candles: list[dict]) -> bool:
    """Volume Profile requires real provider/exchange volume, never tick or CFD volume."""
    real_sources = {"real", "provider_real", "exchange_real", "tick_real"}
    return bool(candles) and all(
        item.get("volume_source") in real_sources and float(item.get("volume") or 0) > 0
        for item in candles
    )


def fetch_preferred_gold_candles(
    timeframe: str,
    outputsize: int = 70,
    *,
    environ: Mapping[str, str] | None = None,
    now: float | None = None,
    admin_commands_only: bool = False,
    ctrader_fetcher=None,
    fallback_fetcher=None,
    minimum_candles: int = 10,
) -> list[dict]:
    """Return one complete validated candle set; never blend providers."""
    if admin_commands_only:
        return []
    if isinstance(outputsize, bool) or isinstance(minimum_candles, bool):
        raise ValueError("Candle counts must be positive integers.")
    try:
        requested_count = int(outputsize)
        required_count = int(minimum_candles)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Candle counts must be positive integers.") from None
    if requested_count < 2 or required_count < 2 or required_count > requested_count:
        raise ValueError("minimum_candles must be between 2 and outputsize.")
    env = environ if environ is not None else current_engine_environment("gold")
    primary = ctrader_fetcher or fetch_ctrader_trendbars
    fallback = fallback_fetcher or _fetch_twelve_data

    try:
        raw_primary = primary(timeframe, requested_count, environ=env)
        candles = _normalize_and_check(
            raw_primary, timeframe, now=now, minimum_candles=required_count
        )
        provider = "ctrader"
        for item in candles:
            item["data_provider"] = provider
        logging.debug("Gold market data accepted from cTrader Primary (%s).", timeframe)
        return candles
    except SafetyGateBlocked:
        raise
    except Exception as primary_error:
        if not _is_expected_provider_failure(primary_error):
            raise
        # Never log URLs, payloads, exception strings from transport layers,
        # or credentials. The error class plus fixed stage is sufficient.
        logging.warning(
            "Gold cTrader Primary rejected (%s); attempting Twelve Data Fallback.",
            _safe_reason(primary_error),
        )

    try:
        raw_fallback = fallback(timeframe, requested_count, environ=env)
        candles = _normalize_and_check(
            raw_fallback, timeframe, now=now, minimum_candles=required_count
        )
        for item in candles:
            item["data_provider"] = "twelve_data"
        logging.warning(
            "Gold market data accepted from Twelve Data Fallback (%s); Volume Profile remains disabled.",
            timeframe,
        )
        return candles
    except SafetyGateBlocked:
        raise
    except Exception as fallback_error:
        if not _is_expected_provider_failure(fallback_error, fallback=True):
            raise
        logging.error(
            "Gold candle providers unavailable: cTrader Primary and Twelve Data Fallback failed (%s).",
            _safe_reason(fallback_error),
        )
        return []
