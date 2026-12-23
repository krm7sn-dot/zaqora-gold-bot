import datetime as dt

import pytest

from gold_bot.market_data import (
    CandleNormalizationError,
    normalize_candles,
)

UTC = dt.timezone.utc


def bars(count=8, interval=300, now=None):
    now = now or dt.datetime(
        2026, 12, 21, 12, 0, tzinfo=UTC
    ).timestamp()
    start = now - (count + 2) * interval
    rows = []

    for i in range(count):
        stamp = dt.datetime.fromtimestamp(
            start + i * interval, UTC
        )
        rows.append({
            "datetime": stamp.isoformat().replace("+00:00", "Z"),
            "open": "2650.123456789",
            "high": "2652.123456789",
            "low": "2649.123456789",
            "close": "2651.123456789",
            "volume": "12.75",
            "volume_source": "exchange_real",
        })

    return rows, now


@pytest.mark.parametrize("reverse", [False, True])
def test_gold_normalization_returns_ascending_order(reverse):
    rows, now = bars()
    payload = list(reversed(rows)) if reverse else rows

    result = normalize_candles(payload, "5min", now=now)
    stamps = [row["datetime"] for row in result]

    assert stamps == sorted(stamps)
    assert len(result) == len(rows)


def test_gold_decimal_prices_and_real_volume_are_preserved():
    rows, now = bars()
    result = normalize_candles(rows, "5min", now=now)

    assert result[-1]["close"] == float("2651.123456789")
    assert result[-1]["volume"] == 12.75
    assert result[-1]["volume_source"] == "exchange_real"


def test_gold_normalization_keeps_the_newest_closed_candle_and_its_price():
    rows, now = bars()
    newest_closed = rows[-1]
    newest_closed["high"] = "2680.00"
    newest_closed["close"] = "2677.75"

    result = normalize_candles(rows, "5min", now=now)

    assert result[-1]["datetime"] == newest_closed["datetime"]
    assert result[-1]["close"] == 2677.75
    assert result[-1]["closed"] is True


def test_gold_normalization_excludes_a_forming_bar_without_dropping_latest_closed():
    rows, now = bars()
    newest_closed = rows[-1]
    newest_closed["high"] = "2680.00"
    newest_closed["close"] = "2677.75"
    forming_stamp = dt.datetime.fromtimestamp(now - 60, UTC)
    rows.append({
        "datetime": forming_stamp.isoformat().replace("+00:00", "Z"),
        "open": "9998",
        "high": "10001",
        "low": "9997",
        "close": "10000",
        "volume": "5",
        "volume_source": "exchange_real",
    })

    result = normalize_candles(rows, "5min", now=now)

    assert result[-1]["datetime"] == newest_closed["datetime"]
    assert result[-1]["close"] == 2677.75
    assert all(row["close"] != 10000 for row in result)


@pytest.mark.parametrize("alias", ["date", "timestamp"])
def test_gold_timestamp_aliases_are_supported(alias):
    rows, now = bars()

    for row in rows:
        value = row.pop("datetime")
        if alias == "date":
            row[alias] = value
        else:
            row[alias] = int(
                dt.datetime.fromisoformat(
                    value.replace("Z", "+00:00")
                ).timestamp()
            )

    result = normalize_candles(rows, "5min", now=now)
    assert all(row["datetime"].endswith("Z") for row in result)


def test_gold_millisecond_epoch_is_supported():
    rows, now = bars()

    for row in rows:
        stamp = dt.datetime.fromisoformat(
            row.pop("datetime").replace("Z", "+00:00")
        ).timestamp()
        row["timestamp"] = int(stamp * 1000)

    assert len(normalize_candles(rows, "5min", now=now)) == len(rows)


def test_gold_forming_bar_is_excluded():
    rows, now = bars()
    rows.append({
        "datetime": dt.datetime.fromtimestamp(
            now - 60, UTC
        ).isoformat(),
        "open": "1",
        "high": "2",
        "low": "1",
        "close": "2",
        "volume": "1",
        "volume_source": "exchange_real",
    })

    result = normalize_candles(rows, "5min", now=now)

    assert all(
        dt.datetime.fromisoformat(
            row["datetime"].replace("Z", "+00:00")
        ).timestamp() + 300 <= now
        for row in result
    )


def test_gold_unexpected_internal_gap_is_rejected():
    rows, now = bars()
    old_stamp = dt.datetime.fromtimestamp(
        now - 7000, UTC
    ).isoformat()
    rows[4]["datetime"] = old_stamp

    with pytest.raises(CandleNormalizationError, match="gap"):
        normalize_candles(rows, "5min", now=now)


@pytest.mark.parametrize("bad", [None, "NaN", "inf", "bad"])
def test_gold_invalid_ohlc_values_are_rejected(bad):
    rows, now = bars()
    rows[2]["close"] = bad

    with pytest.raises(CandleNormalizationError):
        normalize_candles(rows, "5min", now=now)


def test_gold_missing_zero_and_synthetic_volume_are_not_counted():
    rows, now = bars()
    rows[0]["volume"] = "0"
    rows[1].pop("volume")
    rows[2]["volume_source"] = "synthetic"

    result = normalize_candles(rows, "5min", now=now)

    assert result[0]["volume_source"] == "missing"
    assert result[0]["volume"] == 0
    assert result[1]["volume_source"] == "missing"
    assert result[2]["volume"] == 0


def test_gold_duplicate_timestamps_are_rejected():
    rows, now = bars()
    rows[1]["datetime"] = rows[0]["datetime"]

    with pytest.raises(CandleNormalizationError, match="duplicate"):
        normalize_candles(rows, "5min", now=now)


def test_gold_unsupported_timeframe_is_rejected():
    rows, now = bars()

    with pytest.raises(CandleNormalizationError, match="unsupported"):
        normalize_candles(rows, "unsupported", now=now)


def test_gold_payload_with_too_few_candles_is_rejected():
    rows, now = bars(count=1)

    with pytest.raises(CandleNormalizationError):
        normalize_candles(rows, "5min", now=now)



def _rows_at_times(stamps):
    return [
        {
            "datetime": stamp.isoformat().replace("+00:00", "Z"),
            "open": "2650",
            "high": "2652",
            "low": "2649",
            "close": "2651",
            "volume": "10",
            "volume_source": "exchange_real",
        }
        for stamp in stamps
    ]


def test_gold_intraday_weekend_closure_is_still_accepted():
    friday = dt.datetime(2026, 12, 18, 20, 0, tzinfo=UTC)
    sunday = dt.datetime(2026, 12, 20, 22, 0, tzinfo=UTC)
    stamps = [
        friday,
        friday + dt.timedelta(minutes=5),
        sunday,
        sunday + dt.timedelta(minutes=5),
    ]
    now = dt.datetime(2026, 12, 22, 12, 0, tzinfo=UTC).timestamp()

    result = normalize_candles(
        _rows_at_times(stamps), "5min", now=now
    )

    assert len(result) == 4


def test_gold_multiweek_gap_is_rejected_even_when_it_crosses_weekends():
    first = dt.datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    second = dt.datetime(2026, 12, 15, 0, 0, tzinfo=UTC)
    stamps = [
        first,
        first + dt.timedelta(minutes=5),
        second,
        second + dt.timedelta(minutes=5),
    ]
    now = dt.datetime(2026, 12, 16, 12, 0, tzinfo=UTC).timestamp()

    with pytest.raises(CandleNormalizationError, match="gap"):
        normalize_candles(_rows_at_times(stamps), "5min", now=now)


@pytest.mark.parametrize("timeframe", ["1M", "1month"])
def test_gold_monthly_bars_use_calendar_month_close(timeframe):
    baghdad = dt.timezone(dt.timedelta(hours=3))
    rows = [
        {
            "datetime": f"2026-{month:02d}-01 00:00:00",
            "open": "2650",
            "high": "2652",
            "low": "2649",
            "close": "2651",
            "volume": "10",
            "volume_source": "exchange_real",
        }
        for month in (1, 2, 3)
    ]
    before_month_close = dt.datetime(
        2026, 3, 31, 23, 59, tzinfo=baghdad
    ).timestamp()

    result = normalize_candles(
        rows, timeframe, now=before_month_close
    )

    assert len(result) == 2
    from gold_bot.risk_engine import check_candle_freshness

    # The current March bar is still forming one minute before the Baghdad
    # calendar-month boundary, even though 30 elapsed days have passed.
    forming_rows = result + [rows[2]]
    fresh, reason = check_candle_freshness(
        forming_rows, timeframe, now=before_month_close
    )
    assert not fresh
    assert "Unclosed candle" in reason

    month_close = dt.datetime(
        2026, 4, 1, 0, 0, tzinfo=baghdad
    ).timestamp()
    completed = normalize_candles(rows, timeframe, now=month_close)

    assert len(completed) == 3
    assert check_candle_freshness(
        completed, timeframe, now=month_close
    )[0]


def test_gold_midweek_gap_that_crosses_weekend_is_rejected():
    wednesday = dt.datetime(2026, 12, 16, 20, 0, tzinfo=UTC)
    saturday = dt.datetime(2026, 12, 19, 20, 0, tzinfo=UTC)
    stamps = [
        wednesday,
        wednesday + dt.timedelta(minutes=5),
        saturday,
        saturday + dt.timedelta(minutes=5),
    ]
    now = dt.datetime(2026, 12, 22, 12, 0, tzinfo=UTC).timestamp()

    with pytest.raises(CandleNormalizationError, match="gap"):
        normalize_candles(_rows_at_times(stamps), "5min", now=now)


def test_gold_monthly_gap_with_a_missing_month_is_rejected():
    rows = _rows_at_times([
        dt.datetime(2026, 1, 1, tzinfo=UTC),
        dt.datetime(2026, 2, 1, tzinfo=UTC),
        dt.datetime(2026, 4, 1, tzinfo=UTC),
        dt.datetime(2026, 5, 1, tzinfo=UTC),
    ])
    now = dt.datetime(2026, 6, 1, tzinfo=UTC).timestamp()

    with pytest.raises(CandleNormalizationError, match="monthly candle gap"):
        normalize_candles(rows, "1month", now=now)
