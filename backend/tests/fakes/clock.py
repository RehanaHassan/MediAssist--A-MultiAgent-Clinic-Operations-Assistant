from datetime import datetime

from mediassist.clock import ClinicClock


class FixedClock(ClinicClock):
    """A ClinicClock stopped at one UTC moment. Move it with `set()`."""

    def __init__(self, tz: str, utc_now: datetime):
        super().__init__(tz)
        self.set(utc_now)

    def set(self, utc_now: datetime) -> None:
        if utc_now.tzinfo is None:
            raise ValueError("FixedClock needs a timezone-aware UTC time")
        self._utc_now = utc_now

    def utc_now(self) -> datetime:
        return self._utc_now
