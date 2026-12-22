"""opening_hours parser. All times are Indian Standard Time."""
from datetime import datetime, timedelta, timezone

import pytest

from app.hours import IST, is_open, parse


def at(day, time):
    """2026-12-21 is a Monday."""
    h, m = map(int, time.split(":"))
    return datetime(2026, 12, 21 + ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"].index(day), h, m, tzinfo=IST)


@pytest.mark.parametrize("hours,day,time,expected", [
    ("24/7", "Su", "03:00", True),
    # Opening minute is included, closing minute is not.
    ("06:00-22:00", "Mo", "05:59", False), ("06:00-22:00", "Mo", "06:00", True),
    ("06:00-22:00", "Mo", "21:59", True), ("06:00-22:00", "Mo", "22:00", False),
    ("00:00-24:00", "Mo", "23:59", True),
    # Split shifts.
    ("Mo-Fr 08:00-12:00,14:00-20:00", "We", "13:00", False), ("Mo-Fr 08:00-12:00,14:00-20:00", "We", "14:00", True),
    # Past midnight.
    ("22:00-02:00", "Mo", "23:00", True), ("22:00-02:00", "Tu", "01:59", True),
    ("22:00-02:00", "Tu", "02:00", False), ("22:00-02:00", "Tu", "21:59", False),
    ("Sa 22:00-02:00", "Su", "01:00", True), ("Sa 22:00-02:00", "Sa", "01:00", False),
    ("Su 22:00-02:00", "Mo", "01:00", True),                       # week wraps round
    ("22:00-26:00", "Mo", "23:00", True), ("22:00-26:00", "Tu", "01:00", True),
    ("22:00-26:00", "Tu", "02:00", False),
    # Days off, day lists and later rules overriding earlier ones.
    ("Mo-Sa 06:00-22:00; Su off", "Su", "10:00", False), ("Mo-Sa 06:00-22:00; Su off", "Sa", "10:00", True),
    ("06:00-22:00; Su off", "Su", "10:00", False), ("06:00-22:00; Su closed", "Su", "10:00", False),
    ("Mo-Su 06:00-22:00; Fr 12:00-13:00", "Fr", "10:00", False),
    ("Mo,We,Fr 09:00-17:00", "Tu", "10:00", False), ("Mo,We,Fr 09:00-17:00", "We", "10:00", True),
    ("Sa-Mo 09:00-17:00", "Su", "10:00", True), ("Sa-Mo 09:00-17:00", "Tu", "10:00", False),
    ("Mo-Fr", "We", "03:00", True), ("06:00-22:00;", "Mo", "10:00", True),
])
def test_supported_forms(hours, day, time, expected):
    assert is_open(hours, at(day, time)) is expected


@pytest.mark.parametrize("hours", [
    None, "", "   ", ";", "sunrise-sunset", "dawn-dusk", "by appointment", "open", "6am-10pm", "06:00", "06:00-",
    "Mo-Xx 06:00-22:00", "Mo-Fr, 06:00-22:00", "PH off", "06:00-22:00; PH off", "Mo 06:00-22:00 || Tu off",
    "99:99-99:99", "25:00-26:00", "09:75-10:00", "10:00-36:00", "\u0000", "🚻",
])
def test_unknown_or_malformed_is_none_not_a_guess(hours):
    assert parse(hours) is None and is_open(hours, at("Mo", "10:00")) is None


def test_other_time_zones_are_converted_to_ist():
    utc = datetime(2026, 12, 21, 0, 30, tzinfo=timezone.utc)       # 06:00 IST
    assert is_open("06:00-22:00", utc) is True
    assert is_open("06:00-22:00", utc - timedelta(minutes=1)) is False
    # 19:00 UTC on Sunday is already Monday in India.
    assert is_open("Mo 00:00-06:00", datetime(2026, 12, 20, 19, 0, tzinfo=timezone.utc)) is True
