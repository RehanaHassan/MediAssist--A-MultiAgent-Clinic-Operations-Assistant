"""Clinic time. Every date rule (Slots, the 14-day window, "today", reminders) uses this.

Two kinds of time are stored:
- Slot times (Appointment.slot_start) are clinic wall-clock time, stored naive.
- Event timestamps (created_at, approved_at, ...) are UTC, stored via UTCDateTime.
"""

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import Request


class ClinicClock:
    def __init__(self, tz: ZoneInfo | str):
        self.tz = ZoneInfo(tz) if isinstance(tz, str) else tz

    def utc_now(self) -> datetime:
        return datetime.now(timezone.utc)

    def now(self) -> datetime:
        """Current clinic wall-clock time, naive (comparable with slot_start)."""
        return self.to_clinic(self.utc_now())

    def today(self) -> date:
        return self.now().date()

    def to_clinic(self, moment: datetime) -> datetime:
        """Convert an aware datetime to naive clinic wall-clock time."""
        if moment.tzinfo is None:
            raise ValueError("expected a timezone-aware datetime")
        return moment.astimezone(self.tz).replace(tzinfo=None)

    def to_utc(self, wall_time: datetime) -> datetime:
        """Convert naive clinic wall-clock time to an aware UTC datetime."""
        if wall_time.tzinfo is not None:
            raise ValueError("expected naive clinic wall-clock time")
        return wall_time.replace(tzinfo=self.tz).astimezone(timezone.utc)


def get_clock(request: Request) -> ClinicClock:
    """FastAPI dependency: the app's ClinicClock (tests swap in a fixed one)."""
    return request.app.state.clock
