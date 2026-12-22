"""UTC market-session guards shared by Gold and Forex engines."""
from __future__ import annotations

import datetime as dt


ROLLOVER_START_UTC = dt.time(21, 45)
ROLLOVER_END_UTC = dt.time(22, 30)


def is_rollover_window(now: dt.datetime | None = None) -> bool:
    """Return True only during the configured UTC rollover interval.

    Naive datetimes are interpreted as UTC; aware datetimes are converted to
    UTC before comparison. Both interval endpoints are inclusive.
    """
    current = now or dt.datetime.now(dt.timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=dt.timezone.utc)
    current_time = current.astimezone(dt.timezone.utc).time().replace(tzinfo=None)
    return ROLLOVER_START_UTC <= current_time <= ROLLOVER_END_UTC
