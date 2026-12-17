"""Relative dates and times in a chat message, resolved in clinic time (MA-20).

The Appointments agent's model is told what each phrase means, so "kal subah 10 baje"
becomes 2026-12-18 10:00 without the model doing calendar sums:

    >>> find_dates("kal aa sakta hoon?", date(2026, 12, 17))
    [('kal', datetime.date(2026, 12, 18))]
    >>> find_times("subah 10 baje")
    [('subah 10 baje', datetime.time(10, 0))]

Days: aaj/today, kal/tomorrow, parson/day after tomorrow, a weekday in English or Roman
Urdu ("Monday", "jumma"), a weekday alone or after "this"/"is" (the next one, today included), "next"/"agle"
plus a weekday (the next one after today). "kal" is read as tomorrow: it also
means yesterday, so the prompt says to check when the user talks about the past.

Times: "10:30", "10 am", "5:30pm", "10 baje", "saadhe 10" (10:30), "sawa 10" (10:15),
"pone 10" (9:45), with subah/dopahar/shaam/raat (morning, afternoon, evening, night). A
bare hour from 1 to 7 is read as afternoon, as the clinic is closed at night.
"""

import re
from datetime import date, time, timedelta

WEEKDAYS: dict[str, int] = {
    "monday": 0, "peer": 0, "pir": 0, "somwar": 0,
    "tuesday": 1, "tue": 1, "tues": 1, "mangal": 1, "mangalwar": 1,
    "wednesday": 2, "wed": 2, "budh": 2, "budhwar": 2,
    "thursday": 3, "thu": 3, "thurs": 3, "jumeraat": 3, "jumerat": 3, "jumairat": 3,
    "friday": 4, "fri": 4, "juma": 4, "jumma": 4, "jummah": 4, "jumah": 4,
    "saturday": 5, "hafta": 5, "hafte": 5, "sanichar": 5,
    "sunday": 6, "itwar": 6, "itwaar": 6, "ithwar": 6,
}  # fmt: skip

DAY_OFFSETS: dict[str, int] = {
    "aaj": 0, "aj": 0, "today": 0,
    "kal": 1, "kl": 1, "tomorrow": 1,
    "parson": 2, "parsun": 2, "parso": 2, "parsoon": 2, "day after tomorrow": 2,
}  # fmt: skip

THIS = ("this", "is", "iss", "ye", "yeh", "isi")
NEXT = ("next", "agle", "agla", "aglay", "agli", "anay wale", "aane wale", "coming")

# "hafta"/"hafte" also means "week" ("agle hafte" is next week), so they count as
# Saturday only before "ko" or "wale din" ("hafte ko").
_AMBIGUOUS_WEEKDAYS = frozenset({"hafta", "hafte"})

PART_OF_DAY: dict[str, str] = {
    "subah": "am", "subha": "am", "morning": "am", "savere": "am",
    "dopahar": "pm", "dopehar": "pm", "dupehar": "pm", "afternoon": "pm",
    "sham": "pm", "shaam": "pm", "evening": "pm",
    "raat": "night", "night": "night",
}  # fmt: skip

_FRACTIONS = {"saadhe": 30, "sadhe": 30, "sarhe": 30, "sawa": 15, "sava": 15, "pone": -15, "paune": -15, "pauney": -15}

def _alternatives(words) -> str:
    return "|".join(sorted((re.escape(w) for w in words), key=len, reverse=True))


_DAY_RE = re.compile(rf"\b({_alternatives(DAY_OFFSETS)})\b")
_WEEKDAY_RE = re.compile(
    rf"\b(?:({_alternatives(THIS)}|{_alternatives(NEXT)})\s+)?({_alternatives(WEEKDAYS)})\b(\s+(?:ko|wale din))?"
)
_TIME_RE = re.compile(
    rf"\b(?:({_alternatives(PART_OF_DAY)})\s+)?"  # subah
    rf"(?:({_alternatives(_FRACTIONS)})\s+)?"  # saadhe
    r"(\d{1,2})(?::(\d{2}))?"  # 10 or 10:30
    r"\s*(am|pm|a\.m\.|p\.m\.|baje|bje|bajay|o'?clock)?"  # am / baje
    rf"(?:\s+({_alternatives(PART_OF_DAY)}))?\b"  # 10 baje subah
)


def find_dates(message: str, today: date) -> list[tuple[str, date]]:
    """The day phrases in a message with the clinic date each means, in order."""
    text = message.lower()
    found: list[tuple[int, str, date]] = []
    for match in _DAY_RE.finditer(text):
        found.append((match.start(), match.group(0), today + timedelta(days=DAY_OFFSETS[match.group(1)])))
    for match in _WEEKDAY_RE.finditer(text):
        qualifier, name, suffix = match.group(1), match.group(2), match.group(3)
        if name in _AMBIGUOUS_WEEKDAYS and not suffix:
            continue
        ahead = (WEEKDAYS[name] - today.weekday()) % 7  # the next one, today included
        if qualifier in NEXT and ahead == 0:
            ahead = 7
        phrase = text[match.start() : match.end(2)]
        found.append((match.start(), phrase, today + timedelta(days=ahead)))
    found.sort(key=lambda item: item[0])
    return [(phrase, day) for _start, phrase, day in found]


def find_times(message: str) -> list[tuple[str, time]]:
    """The clock times in a message, in order. A number counts as a time only with
    a colon, am/pm, "baje", a part of the day or a fraction word (so "2 din" is not 2:00)."""
    text = message.lower()
    found: list[tuple[str, time]] = []
    for match in _TIME_RE.finditer(text):
        before, fraction, hour_text, minute_text, unit, after = match.groups()
        part = before or after
        if not (minute_text or unit or part or fraction):
            continue
        hour, minute = int(hour_text), int(minute_text or 0)
        if hour > 23 or minute > 59:
            continue
        if fraction:
            minute = _FRACTIONS[fraction] % 60
            hour = hour - 1 if _FRACTIONS[fraction] < 0 else hour
        unit = (unit or "").replace(".", "")
        meridian = unit if unit in ("am", "pm") else PART_OF_DAY.get(part or "")
        if hour <= 12:
            if meridian == "pm" and hour < 12:
                hour += 12
            elif meridian == "night" and 5 <= hour < 12:
                hour += 12
            elif meridian == "am" and hour == 12:
                hour = 0
            elif meridian is None and 1 <= hour <= 7:
                hour += 12  # a bare "5 baje" at a clinic is 17:00
        found.append((match.group(0).strip(), time(hour % 24, minute)))
    return found


def describe(message: str, today: date) -> str:
    """One line for the agent's prompt: what each date and time phrase means, or ""."""
    parts = [f"'{phrase}' = {day.strftime('%A')} {day.isoformat()}" for phrase, day in find_dates(message, today)]
    parts += [f"'{phrase}' = {moment.strftime('%H:%M')}" for phrase, moment in find_times(message)]
    if not parts:
        return ""
    return "Dates and times in the user's latest message, in clinic time: " + "; ".join(parts) + "."


def calendar(today: date, days: int = 15) -> str:
    """The next two weeks, one line, so the model never has to work out a weekday."""
    return ", ".join(f"{(today + timedelta(days=n)).strftime('%a')} {(today + timedelta(days=n)).isoformat()}" for n in range(days))
