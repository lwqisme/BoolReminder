"""US equity daily-bar boundaries for LEAPS V4, independent of the host timezone."""
from datetime import date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from drawdown.leaps_option_outcomes import easter_sunday

NY = ZoneInfo("America/New_York")
DAY = timedelta(days=1)
# Exchange-wide exceptional closures within the preview's 30-year horizon.
_EXTRA_CLOSURES = {
    date(2001, 9, d) for d in (11, 12, 13, 14)
} | {
    date(2004, 6, 11), date(2007, 1, 2), date(2012, 10, 29), date(2012, 10, 30),
    date(2018, 12, 5), date(2025, 1, 9),
}


def _nth(year, month, weekday, n):
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


@lru_cache(maxsize=64)
def _holidays(year):
    # NYSE does not observe a Saturday New Year on the preceding Friday.
    new_year = date(year, 1, 1)
    may_end = date(year, 5, 31)
    closed = {
        new_year + DAY if new_year.weekday() == 6 else new_year,
        _nth(year, 2, 0, 3), easter_sunday(year) - 2 * DAY,
        may_end - may_end.weekday() * DAY, _nth(year, 9, 0, 1), _nth(year, 11, 3, 4),
    }
    if year >= 1998:
        closed.add(_nth(year, 1, 0, 3))
    fixed = [(7, 4), (12, 25)]
    if year >= 2022:
        fixed.append((6, 19))
    for month, day in fixed:
        d = date(year, month, day)
        closed.add(d + {5: -1, 6: 1}.get(d.weekday(), 0) * DAY)
    return frozenset(closed)


def is_session(d):
    return d.weekday() < 5 and d not in _holidays(d.year) and d not in _EXTRA_CLOSURES


def sessions(start, end):
    return [d for i in range((end - start).days + 1) if is_session(d := start + i * DAY)]


def last_complete_session(now=None):
    """Regular 16:00 ET or scheduled 13:00 ET early close. Verify availability separately."""
    local = (now or datetime.now(NY)).astimezone(NY)
    d = local.date()
    early = (d.month, d.day) in {(7, 3), (12, 24)} or d == _nth(d.year, 11, 3, 4) + DAY
    if local.hour < (13 if early else 16):
        d -= DAY
    while not is_session(d):
        d -= DAY
    return d
