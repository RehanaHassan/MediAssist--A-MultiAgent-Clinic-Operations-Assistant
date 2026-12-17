"""MA-20: relative dates and times in chat messages, in clinic time."""

from datetime import date, time

import pytest

from mediassist.dates import calendar, describe, find_dates, find_times

THURSDAY = date(2026, 12, 17)


@pytest.mark.parametrize(
    "message, expected",
    [
        ("aaj", [("aaj", date(2026, 12, 17))]),
        ("Kal aa sakta hoon?", [("kal", date(2026, 12, 18))]),
        ("tomorrow please", [("tomorrow", date(2026, 12, 18))]),
        ("parson", [("parson", date(2026, 12, 19))]),
        ("next Monday", [("next monday", date(2026, 12, 21))]),
        ("is Friday ko", [("is friday", date(2026, 12, 18))]),
        ("agle jumma", [("agle jumma", date(2026, 12, 18))]),
        ("Thursday", [("thursday", date(2026, 12, 17))]),  # today counts
        ("next Thursday", [("next thursday", date(2026, 12, 24))]),
        ("peer ko", [("peer", date(2026, 12, 21))]),
        ("hafte ko", [("hafte", date(2026, 12, 19))]),
        ("agle hafte", []),  # "next week", not Saturday
        ("sun lo", []),
        ("Dr. Sara kab free hain?", []),
    ],
)
def test_find_dates(message, expected):
    assert find_dates(message, THURSDAY) == expected


@pytest.mark.parametrize(
    "message, expected",
    [
        ("subah 10 baje", [("subah 10 baje", time(10, 0))]),
        ("10 baje subah", [("10 baje subah", time(10, 0))]),
        ("shaam 5 baje", [("shaam 5 baje", time(17, 0))]),
        ("dopahar 2 baje", [("dopahar 2 baje", time(14, 0))]),
        ("raat 8 baje", [("raat 8 baje", time(20, 0))]),
        ("3 baje", [("3 baje", time(15, 0))]),  # a bare afternoon hour
        ("saadhe 10 baje", [("saadhe 10 baje", time(10, 30))]),
        ("sawa 11", [("sawa 11", time(11, 15))]),
        ("pone 10", [("pone 10", time(9, 45))]),
        ("10:30", [("10:30", time(10, 30))]),
        ("5pm", [("5pm", time(17, 0))]),
        ("9 am", [("9 am", time(9, 0))]),
        ("2 din baad", []),
        ("appointment 12", []),
    ],
)
def test_find_times(message, expected):
    assert find_times(message) == expected


def test_describe_for_the_prompt():
    assert describe("kal subah 10 baje", THURSDAY) == (
        "Dates and times in the user's latest message, in clinic time: "
        "'kal' = Friday 2026-12-18; 'subah 10 baje' = 10:00."
    )
    assert describe("hello", THURSDAY) == ""


def test_calendar_covers_the_booking_window():
    days = calendar(THURSDAY).split(", ")
    assert days[0] == "Thu 2026-12-17" and days[-1] == "Thu 2026-12-31"
    assert len(days) == 15
