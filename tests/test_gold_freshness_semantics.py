import datetime as dt

import pytest

from gold_bot.market_intelligence import _validate_candle_series
from gold_bot.risk_engine import check_candle_freshness

UTC = dt.timezone.utc


def _candles(starts, *, closed_marker=True):
    rows = []
    for stamp in starts:
        row = {
            "datetime": dt.datetime.fromtimestamp(stamp, UTC).isoformat(),
            "open": 1.0,
            "high": 2.0,
            "low": 0.5,
            "close": 1.5,
        }
        if closed_marker:
            row["closed"] = True
        rows.append(row)
    return rows


def test_risk_freshness_checks_close_state_separately_from_start_age():
    now = 10_000.0
    # Latest candle starts 200 seconds ago but its 5m close is still in the future.
    candles = _candles([now - 900, now - 200])

    ok, reason = check_candle_freshness(candles, "5min", now=now)

    assert not ok
    assert "Unclosed candle" in reason


def test_risk_freshness_age_is_measured_from_candle_start_at_current_boundary():
    now = 10_000.0
    # 5m default age limit: 300 * 2 + 60 = 660 seconds.
    candles = _candles([now - 1_000, now - 660])

    assert check_candle_freshness(candles, "5min", now=now)[0]


def test_risk_freshness_rejects_one_second_beyond_current_age_limit():
    now = 10_000.0
    candles = _candles([now - 1_000, now - 661])

    ok, reason = check_candle_freshness(candles, "5min", now=now)

    assert not ok
    assert "Stale" in reason


def test_market_intelligence_checks_closed_marker_separately_from_start_age():
    now = 10_000.0
    # Last start is fresh by age but close time is 100 seconds in the future.
    candles = _candles([now - 1_000, now - 700, now - 200])

    assert _validate_candle_series(candles, "5min", now)[1] == "unclosed_candle"


def test_market_intelligence_age_uses_last_candle_start_and_same_limit():
    now = 10_000.0
    accepted = _candles([now - 1_000, now - 800, now - 660])
    stale = _candles([now - 1_000, now - 800, now - 661])

    assert _validate_candle_series(accepted, "5min", now) == (True, "fresh")
    assert _validate_candle_series(stale, "5min", now) == (False, "stale_closed_candle")


def test_market_intelligence_legacy_unmarked_series_ages_penultimate_start():
    now = 10_000.0
    # Last item is the forming bar; the penultimate start is used for age.
    candles = _candles([now - 1_000, now - 660, now - 100], closed_marker=False)

    assert _validate_candle_series(candles, "5min", now) == (True, "fresh")
