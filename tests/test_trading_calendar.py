"""Pin the trading calendar against known NYSE closures (deterministic)."""
import datetime as dt

import pytest

from meridian.trading_calendar import (
    is_trading_day,
    last_trading_day,
    prior_trading_day,
    us_market_holidays,
)

# Known observed NYSE full closes.
KNOWN_HOLIDAYS = [
    dt.date(2026, 1, 1),    # New Year's Day (Thu)
    dt.date(2026, 1, 19),   # MLK Day
    dt.date(2026, 2, 16),   # Washington's Birthday
    dt.date(2026, 4, 3),    # Good Friday (Easter 2026-04-05)
    dt.date(2026, 5, 25),   # Memorial Day
    dt.date(2026, 6, 19),   # Juneteenth (Fri)
    dt.date(2026, 7, 3),    # Independence Day observed (Jul 4 = Sat)
    dt.date(2026, 9, 7),    # Labor Day
    dt.date(2026, 11, 26),  # Thanksgiving
    dt.date(2026, 12, 25),  # Christmas (Fri)
    dt.date(2025, 4, 18),   # Good Friday 2025
    dt.date(2025, 7, 4),    # Independence Day 2025 (Fri)
    dt.date(2027, 7, 5),    # Independence Day observed (Jul 4 2027 = Sun)
    dt.date(2027, 12, 24),  # Christmas observed (Dec 25 2027 = Sat)
]

KNOWN_TRADING_DAYS = [
    dt.date(2026, 7, 2),    # Thu before the observed 4th
    dt.date(2026, 7, 6),    # Mon after the 4th
    dt.date(2026, 11, 27),  # day after Thanksgiving (half day, still a session)
    dt.date(2021, 12, 31),  # Jan 1 2022 = Sat: NYSE did NOT observe on Dec 31
]


@pytest.mark.parametrize("d", KNOWN_HOLIDAYS)
def test_known_holidays_are_not_trading_days(d):
    assert not is_trading_day(d)
    assert d in us_market_holidays(d.year)


@pytest.mark.parametrize("d", KNOWN_TRADING_DAYS)
def test_known_trading_days(d):
    assert is_trading_day(d)


def test_weekends_never_trade():
    assert not is_trading_day(dt.date(2026, 7, 4))   # Sat
    assert not is_trading_day(dt.date(2026, 7, 5))   # Sun


def test_prior_trading_day_skips_holiday_weekend():
    # From Mon 2026-07-06 the prior session is Thu 2026-07-02
    # (Fri 7/3 observed holiday, 7/4-7/5 weekend).
    assert prior_trading_day(dt.date(2026, 7, 6)) == dt.date(2026, 7, 2)


def test_last_trading_day_on_holiday():
    assert last_trading_day(dt.date(2026, 7, 3)) == dt.date(2026, 7, 2)
    assert last_trading_day(dt.date(2026, 7, 6)) == dt.date(2026, 7, 6)
