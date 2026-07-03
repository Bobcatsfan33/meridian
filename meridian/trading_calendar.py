"""US equity market trading calendar (stdlib only, deterministic).

Full-session NYSE holidays computed by rule — no network, no dependencies.
Used to stop the EOD pipeline from attributing sessions that never happened
(e.g. running postclose on July 3, 2026, the observed Independence Day).

Rules implemented (NYSE full closes):
  New Year's Day, MLK Day, Washington's Birthday, Good Friday, Memorial Day,
  Juneteenth, Independence Day, Labor Day, Thanksgiving, Christmas.
Saturday holidays are observed the prior Friday, Sunday holidays the next
Monday — except New Year's Day falling on a Saturday, which NYSE does not
observe (the prior Dec 31 remains a trading day).

Half days (early closes) are still trading days and are not modeled here.
"""
from __future__ import annotations

import datetime as dt
from functools import lru_cache


def _easter(year: int) -> dt.date:
    """Gregorian Easter Sunday (Anonymous/Meeus algorithm)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return dt.date(year, month, day + 1)


def _observed(d: dt.date) -> dt.date:
    """Sat -> prior Fri, Sun -> next Mon (standard NYSE observance shift)."""
    if d.weekday() == 5:
        return d - dt.timedelta(days=1)
    if d.weekday() == 6:
        return d + dt.timedelta(days=1)
    return d


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
    d = dt.date(year, month, 1)
    d += dt.timedelta(days=(weekday - d.weekday()) % 7)
    return d + dt.timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> dt.date:
    nxt = dt.date(year + (month == 12), month % 12 + 1, 1)
    d = nxt - dt.timedelta(days=1)
    return d - dt.timedelta(days=(d.weekday() - weekday) % 7)


@lru_cache(maxsize=32)
def us_market_holidays(year: int) -> frozenset[dt.date]:
    """Observed NYSE full-close holidays for `year`."""
    hols: set[dt.date] = {
        _nth_weekday(year, 1, 0, 3),               # MLK Day
        _nth_weekday(year, 2, 0, 3),               # Washington's Birthday
        _easter(year) - dt.timedelta(days=2),      # Good Friday
        _last_weekday(year, 5, 0),                 # Memorial Day
        _observed(dt.date(year, 6, 19)),           # Juneteenth
        _observed(dt.date(year, 7, 4)),            # Independence Day
        _nth_weekday(year, 9, 0, 1),               # Labor Day
        _nth_weekday(year, 11, 3, 4),              # Thanksgiving
        _observed(dt.date(year, 12, 25)),          # Christmas
    }
    ny = dt.date(year, 1, 1)
    if ny.weekday() == 6:                          # Sun -> observed Mon Jan 2
        hols.add(dt.date(year, 1, 2))
    elif ny.weekday() < 5:                         # Sat: NOT observed by NYSE
        hols.add(ny)
    return frozenset(hols)


def is_trading_day(d: dt.date) -> bool:
    """True when US equity markets hold a session on `d`."""
    return d.weekday() < 5 and d not in us_market_holidays(d.year)


def prior_trading_day(d: dt.date) -> dt.date:
    """The most recent trading day strictly before `d`."""
    p = d - dt.timedelta(days=1)
    while not is_trading_day(p):
        p -= dt.timedelta(days=1)
    return p


def last_trading_day(d: dt.date) -> dt.date:
    """`d` itself if it's a trading day, else the most recent one before it."""
    return d if is_trading_day(d) else prior_trading_day(d)
