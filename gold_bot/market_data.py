"""Shared, fail-closed normalization for provider OHLCV candle payloads."""
from __future__ import annotations

import datetime as dt
import math
from decimal import Decimal, InvalidOperation
from typing import Any

UTC = dt.timezone.utc
BAGHDAD = dt.timezone(dt.timedelta(hours=3))
_MONTHLY_TIMEFRAMES = frozenset({"1M", "1month"})
_INTERVALS = {
    "1m": 60, "1min": 60,
    "5m": 300, "5min": 300,
    "15m": 900, "15min": 900,
    "30m": 1800, "30min": 1800,
    "1h": 3600, "1H": 3600,
    "4h": 14400, "4H": 14400,
    "1d": 86400, "1D": 86400, "1day": 86400,
    "1w": 604800, "1W": 604800, "1week": 604800,
    "1M": 2592000, "1month": 2592000,
}
_REAL_VOLUME_SOURCES = {"real", "provider_real", "exchange_real", "tick_real"}
_MAX_WEEKEND_CLOSURE_SECONDS = 60 * 60 * 60

# Stable reason code used when timeframe candle provenance cannot be trusted.
DATA_PROVIDER_MISMATCH = "DATA_PROVIDER_MISMATCH"


class CandleNormalizationError(ValueError):
    """Provider candles cannot safely be normalized."""


def _number(value: Any, field: str, index: int) -> float:
    if value is None or isinstance(value, bool):
        raise CandleNormalizationError(f"{field} missing/invalid at candle {index}")
    try:
        number = float(Decimal(str(value).strip()))
    except (InvalidOperation, ValueError, TypeError, OverflowError):
        raise CandleNormalizationError(
            f"{field} is not numeric at candle {index}"
        ) from None
    if not math.isfinite(number):
        raise CandleNormalizationError(f"{field} is not finite at candle {index}")
    return number


def _timestamp(candle: dict, index: int) -> dt.datetime:
    raw = candle.get("datetime")
    if raw in (None, ""):
        raw = candle.get("date")
    if raw in (None, ""):
        raw = candle.get("timestamp")
    if raw in (None, ""):
        raise CandleNormalizationError(f"timestamp missing at candle {index}")
    try:
        if isinstance(raw, (int, float, Decimal)) or (
            isinstance(raw, str) and raw.strip().replace(".", "", 1).isdigit()
        ):
            stamp = float(raw)
            if abs(stamp) >= 100_000_000_000:
                stamp /= 1000.0
            value = dt.datetime.fromtimestamp(stamp, UTC)
        else:
            value = dt.datetime.fromisoformat(
                str(raw).strip().replace("Z", "+00:00")
            )
            if value.tzinfo is None:
                value = value.replace(tzinfo=BAGHDAD)
            value = value.astimezone(UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        raise CandleNormalizationError(
            f"timestamp invalid at candle {index}"
        ) from None
    return value


def candle_close_time(stamp: dt.datetime, timeframe: str) -> dt.datetime:
    """Return a bar's exclusive close boundary in UTC.

    Monthly candles use the next calendar-month boundary in Baghdad time,
    preserving the source bar's local clock time. This works for both
    Twelve Data's Asia/Baghdad timestamps and cTrader's explicit UTC stamps.
    """
    interval = _INTERVALS.get(str(timeframe))
    if interval is None:
        raise CandleNormalizationError(f"unsupported timeframe: {timeframe}")
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    if str(timeframe) in _MONTHLY_TIMEFRAMES:
        local_start = stamp.astimezone(BAGHDAD)
        year = local_start.year + (1 if local_start.month == 12 else 0)
        month = 1 if local_start.month == 12 else local_start.month + 1
        return local_start.replace(
            year=year, month=month, day=1
        ).astimezone(UTC)
    return stamp.astimezone(UTC) + dt.timedelta(seconds=interval)


def _crosses_weekend(left: dt.datetime, right: dt.datetime) -> bool:
    day = left.date()
    while day < right.date():
        day += dt.timedelta(days=1)
        if day.weekday() >= 5:
            return True
    return False


def same_candle_provider(*frames: Any) -> bool:
    """Require every candle in every timeframe to carry one identical provider."""
    if not frames:
        return False

    selected_providers = []
    for candles in frames:
        if not isinstance(candles, (list, tuple)) or not candles:
            return False
        frame_providers = set()
        for candle in candles:
            if not isinstance(candle, dict):
                return False
            provider = candle.get("data_provider")
            if not isinstance(provider, str) or not provider.strip():
                return False
            frame_providers.add(provider.strip().lower())
        if len(frame_providers) != 1:
            return False
        selected_providers.append(next(iter(frame_providers)))

    return len(set(selected_providers)) == 1


def normalize_candles(
    payload: Any,
    timeframe: str,
    *,
    now: float | None = None,
    gap_tolerance_intervals: float = 3.0,
) -> list[dict]:
    """Return closed OHLCV bars in ascending UTC order; reject corrupt/gapped series."""
    interval = _INTERVALS.get(str(timeframe))
    if interval is None:
        raise CandleNormalizationError(f"unsupported timeframe: {timeframe}")
    if isinstance(payload, dict):
        payload = payload.get("values")
    if not isinstance(payload, (list, tuple)) or len(payload) < 2:
        raise CandleNormalizationError(
            "provider payload must contain at least two candles"
        )
    try:
        current = dt.datetime.fromtimestamp(
            float(now) if now is not None else dt.datetime.now(UTC).timestamp(),
            UTC,
        )
    except (TypeError, ValueError, OverflowError, OSError):
        raise CandleNormalizationError("invalid reference time") from None

    rows = []
    seen = set()
    for index, candle in enumerate(payload):
        if not isinstance(candle, dict):
            raise CandleNormalizationError(f"candle {index} is not an object")
        stamp = _timestamp(candle, index)
        if stamp in seen:
            raise CandleNormalizationError(
                f"duplicate candle timestamp at index {index}"
            )
        seen.add(stamp)

        values = {
            key: _number(candle.get(key), key, index)
            for key in ("open", "high", "low", "close")
        }
        if (
            values["high"] < max(values["open"], values["close"])
            or values["low"] > min(values["open"], values["close"])
            or values["high"] < values["low"]
        ):
            raise CandleNormalizationError(
                f"invalid OHLC range at candle {index}"
            )

        raw_volume = candle.get("volume")
        if raw_volume in (None, ""):
            volume, source = 0.0, "missing"
        else:
            volume = _number(raw_volume, "volume", index)
            if volume < 0:
                raise CandleNormalizationError(
                    f"negative volume at candle {index}"
                )
            source = str(candle.get("volume_source") or "unknown").strip().lower()
            if volume <= 0:
                volume, source = 0.0, "missing"
            elif source not in _REAL_VOLUME_SOURCES:
                volume = 0.0

        if candle_close_time(stamp, timeframe) <= current:
            rows.append({
                **values,
                "volume": volume,
                "volume_source": source,
                "datetime": stamp.isoformat().replace("+00:00", "Z"),
                "closed": True,
            })

    rows.sort(key=lambda row: row["datetime"])
    if len(rows) < 2:
        raise CandleNormalizationError(
            "fewer than two closed candles remain"
        )

    parsed = [
        dt.datetime.fromisoformat(row["datetime"].replace("Z", "+00:00"))
        for row in rows
    ]
    monthly = str(timeframe) in _MONTHLY_TIMEFRAMES
    tolerance = max(
        interval * float(gap_tolerance_intervals),
        interval + 1,
    )
    for left, right in zip(parsed, parsed[1:]):
        delta = (right - left).total_seconds()
        if delta <= 0:
            raise CandleNormalizationError(
                "timestamps are not strictly increasing"
            )

        if monthly:
            month_delta = (
                (right.year - left.year) * 12 + right.month - left.month
            )
            if month_delta != 1:
                raise CandleNormalizationError(
                    "unexpected monthly candle gap"
                )
            continue

        if delta <= tolerance:
            continue

        # Intraday feeds legitimately pause for the weekly market closure.
        # Only a Friday-to-Sunday/Monday transition is eligible; a gap that
        # starts midweek must not be excused merely because it crosses Saturday.
        weekend_limit = _MAX_WEEKEND_CLOSURE_SECONDS + (2 * interval)
        weekend_gap = (
            interval < 86400
            and left.weekday() == 4
            and right.weekday() in {6, 0}
            and delta <= weekend_limit
            and _crosses_weekend(left, right)
        )
        if not weekend_gap:
            raise CandleNormalizationError("unexpected internal candle gap")

    return rows
