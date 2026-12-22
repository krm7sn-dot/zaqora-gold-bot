from types import SimpleNamespace

import pytest

from gold_bot.ctrader_provider import _worker_trendbar_to_candle, _worker_validate_bars


def test_gold_ctrader_trendbar_conversion_uses_relative_price_deltas():
    bar = SimpleNamespace(low=110000, deltaOpen=1000, deltaHigh=3000, deltaClose=2000, utcTimestampInMinutes=17900000, volume=456)
    result = _worker_trendbar_to_candle(bar, digits=5)
    assert result["open"] == 1.11
    assert result["high"] == 1.13
    assert result["low"] == 1.1
    assert result["close"] == 1.12
    assert result["volume"] == 456
    assert result["volume_source"] == "ctrader_tick_volume"
    assert result["datetime"].endswith("Z")


def test_gold_ctrader_worker_validation_rejects_short_duplicate_and_invalid_bars():
    sample = {"datetime": "2026-12-20T00:00:00Z", "open": 1.1, "high": 1.2, "low": 1.0, "close": 1.1, "volume": 10}
    with pytest.raises(ValueError, match="too short"):
        _worker_validate_bars([sample], count=20)
    with pytest.raises(ValueError, match="duplicate"):
        _worker_validate_bars([sample, dict(sample)], count=2)
    invalid = {**sample, "high": 0.9}
    with pytest.raises(ValueError, match="invalid high"):
        _worker_validate_bars([sample, {**invalid, "datetime": "2026-12-20T01:00:00Z"}], count=2)
