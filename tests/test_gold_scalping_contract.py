import datetime as dt

import pytest

from gold_bot.market_data import CandleNormalizationError, normalize_candles
from gold_bot.market_data_provider import CandleProviderRejected, _normalize_and_check, fetch_preferred_gold_candles, volume_profile_enabled
from gold_bot.pro_analyzer import MegaMarketAnalyzer

UTC = dt.timezone.utc


def _raw_bars(count=24, interval=300, *, now=1_800_000_000, volume_source="exchange_real"):
    first = now - (count + 2) * interval
    rows = []
    for index in range(count):
        opening = 2600.0 + index * 0.2
        closing = opening + 0.1
        stamp = dt.datetime.fromtimestamp(first + index * interval, UTC)
        rows.append({
            "datetime": stamp.isoformat().replace("+00:00", "Z"),
            "open": opening,
            "high": closing + 0.2,
            "low": opening - 0.2,
            "close": closing,
            "volume": 12.0,
            "volume_source": volume_source,
        })
    return rows


def _normalized(rows, timeframe="5min", *, now=1_800_000_000):
    return normalize_candles(rows, timeframe, now=now)


def test_normalized_scalping_inputs_are_all_closed_and_last_is_latest():
    now = 1_800_000_000
    candles = _normalized(_raw_bars(now=now), now=now)

    assert candles
    assert all(candle["closed"] is True for candle in candles)
    assert all(
        dt.datetime.fromisoformat(candle["datetime"].replace("Z", "+00:00")).timestamp() + 300 <= now
        for candle in candles
    )
    starts = [
        dt.datetime.fromisoformat(candle["datetime"].replace("Z", "+00:00")).timestamp()
        for candle in candles
    ]
    assert starts[-1] == max(starts)


def test_scalping_analyzer_uses_latest_normalized_closed_candle():
    now = 1_800_000_000
    candles = _normalized(_raw_bars(now=now), now=now)
    h4 = _normalized(_raw_bars(24, 14_400, now=now), "4h", now=now)

    analyzer = MegaMarketAnalyzer(candles, h4)

    assert analyzer.ltf["close"][-1] == candles[-1]["close"]
    assert candles[-1]["closed"] is True


def test_scalping_signal_is_deterministic_for_identical_closed_data():
    now = 1_800_000_000
    candles = _normalized(_raw_bars(now=now), now=now)
    h4 = _normalized(_raw_bars(24, 14_400, now=now), "4h", now=now)
    analyzer = MegaMarketAnalyzer(candles, h4)

    first = analyzer.generate_scalping_signal()
    second = analyzer.generate_scalping_signal()

    assert first == second


def test_scalping_returns_wait_for_short_series():
    now = 1_800_000_000
    short = _normalized(_raw_bars(8, now=now), now=now)
    h4 = _normalized(_raw_bars(24, 14_400, now=now), "4h", now=now)

    result = MegaMarketAnalyzer(short, h4).generate_scalping_signal()

    assert result["signal"] == "WAIT"
    assert result["confidence"] == 0


def test_malformed_provider_candles_are_rejected_as_controlled_provider_error():
    now = 1_800_000_000
    malformed = _raw_bars(now=now)
    malformed[4]["high"] = malformed[4]["low"] - 1

    with pytest.raises(CandleProviderRejected, match="normalization failed"):
        _normalize_and_check(malformed, "5min", now=now, minimum_candles=15)


def test_production_provider_path_returns_empty_for_malformed_primary_and_fallback():
    now = 1_800_000_000
    malformed = _raw_bars(now=now)
    malformed[4]["high"] = malformed[4]["low"] - 1

    result = fetch_preferred_gold_candles(
        "5min",
        24,
        environ={},
        now=now,
        ctrader_fetcher=lambda timeframe, count, *, environ: malformed,
        fallback_fetcher=lambda timeframe, count, *, environ: malformed,
        minimum_candles=15,
    )

    assert result == []


@pytest.mark.parametrize("source", ["synthetic", "tick", "tick_volume", "tick_real"])
def test_synthetic_and_tick_volume_sources_are_not_real_volume(source):
    now = 1_800_000_000
    candles = _normalized(_raw_bars(now=now, volume_source=source), now=now)
    h4 = _normalized(_raw_bars(24, 14_400, now=now), "4h", now=now)

    analyzer = MegaMarketAnalyzer(candles, h4)

    assert analyzer.ltf_has_real_vol is False
    assert volume_profile_enabled(candles) is False
