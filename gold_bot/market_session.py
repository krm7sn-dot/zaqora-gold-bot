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

    
def is_weekend_market_closure(now: dt.datetime | None = None) -> bool:
    """Preserve the existing Gold weekend guard contract in UTC.

    Friday from 20:00 UTC and Sunday through 22:59:59 UTC are blocked.
    Saturday is intentionally not blocked by the current contract.
    """
    current = now or dt.datetime.now(dt.timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=dt.timezone.utc)
    current = current.astimezone(dt.timezone.utc)
    return (
        (current.weekday() == 4 and current.hour >= 20)
        or (current.weekday() == 6 and current.hour <= 22)
    )
