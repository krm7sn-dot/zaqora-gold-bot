import datetime as dt

import pytest

from gold_bot.market_session import is_rollover_window


@pytest.mark.parametrize(
    ("clock", "expected"),
    [
        (dt.datetime(2026, 1, 5, 21, 44, 59, tzinfo=dt.timezone.utc), False),
        (dt.datetime(2026, 1, 5, 21, 45, tzinfo=dt.timezone.utc), True),
        (dt.datetime(2026, 1, 5, 22, 0, tzinfo=dt.timezone.utc), True),
        (dt.datetime(2026, 1, 5, 22, 30, tzinfo=dt.timezone.utc), True),
        (dt.datetime(2026, 1, 5, 22, 30, 1, tzinfo=dt.timezone.utc), False),
        (dt.datetime(2026, 1, 5, 23, 0, tzinfo=dt.timezone.utc), False),
    ],
)
def test_gold_rollover_window_uses_exact_utc_boundaries(clock, expected):
    assert is_rollover_window(clock) is expected


def test_gold_rollover_window_converts_baghdad_time_to_utc():
    baghdad = dt.timezone(dt.timedelta(hours=3))
    assert is_rollover_window(dt.datetime(2026, 1, 6, 1, 0, tzinfo=baghdad))
    assert not is_rollover_window(dt.datetime(2026, 1, 6, 2, 0, tzinfo=baghdad))


def test_gold_naive_datetime_is_interpreted_as_utc():
    assert is_rollover_window(dt.datetime(2026, 1, 5, 22, 0))
    assert not is_rollover_window(dt.datetime(2026, 1, 5, 23, 0))
