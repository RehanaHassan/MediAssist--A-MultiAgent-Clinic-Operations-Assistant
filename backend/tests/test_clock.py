from datetime import datetime, timezone

import pytest

from mediassist.clock import ClinicClock
from mediassist.config import Settings


def test_converts_between_utc_and_karachi_wall_time():
    clock = ClinicClock("Asia/Karachi")  # UTC+5, no DST

    assert clock.to_clinic(datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc)) == datetime(2026, 12, 21, 9, 0)
    assert clock.to_utc(datetime(2026, 12, 21, 9, 0)) == datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc)


def test_clinic_date_can_differ_from_utc_date():
    clock = ClinicClock("Asia/Karachi")

    assert clock.to_clinic(datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc)).date().day == 22


def test_now_is_naive_wall_time():
    assert ClinicClock("Asia/Karachi").now().tzinfo is None


def test_app_uses_configured_timezone(app):
    assert str(app.state.clock.tz) == "Asia/Karachi"


def test_unknown_timezone_rejected():
    with pytest.raises(ValueError):
        Settings(_env_file=None, clinic_timezone="Mars/Olympus")
