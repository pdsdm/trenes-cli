import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .errors import UsageError
from .stations import normalise

MADRID = ZoneInfo("Europe/Madrid")
DAYS = {
    "mon": 0, "monday": 0, "lun": 0, "lunes": 0,
    "tue": 1, "tuesday": 1, "mar": 1, "martes": 1,
    "wed": 2, "wednesday": 2, "mie": 2, "miercoles": 2,
    "thu": 3, "thursday": 3, "jue": 3, "jueves": 3,
    "fri": 4, "friday": 4, "vie": 4, "viernes": 4,
    "sat": 5, "saturday": 5, "sab": 5, "sabado": 5,
    "sun": 6, "sunday": 6, "dom": 6, "domingo": 6,
}
PARTS = {
    "morning": ("06:00", "13:00"), "manana": ("06:00", "13:00"),
    "afternoon": ("15:00", "21:00"), "tarde": ("15:00", "21:00"),
    "night": ("19:00", "23:59"), "noche": ("19:00", "23:59"),
    "any": ("00:00", "23:59"),
}


def today() -> date:
    return datetime.now(MADRID).date()


def parse_day(text: str) -> date:
    if text in ("today", "hoy"):
        return today()
    if text in ("tomorrow", "manana", "mañana"):
        return today() + timedelta(days=1)
    weekday = DAYS.get(normalise(text))
    if weekday is not None:
        return today() + timedelta(days=(weekday - today().weekday()) % 7)
    try:
        if match := re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{4}))?", text):
            day, month = int(match[1]), int(match[2])
            if match[3]:
                return date(int(match[3]), month, day)
            this_year = date(today().year, month, day)
            return this_year if this_year >= today() else date(today().year + 1, month, day)
        return date.fromisoformat(text)
    except ValueError:
        raise UsageError(f"{text!r} is not a date. Use 2027-02-05, 5/2, viernes, today or tomorrow.") from None


def parse_time(text: str) -> time:
    if not re.fullmatch(r"\d{1,2}:\d{2}", text):
        raise UsageError(f"{text!r} is not a time. Use HH:MM.")
    hour, minute = map(int, text.split(":"))
    try:
        return time(hour, minute)
    except ValueError:
        raise UsageError(f"{text!r} is not a time. Use HH:MM.") from None


@dataclass(frozen=True)
class Window:
    start: time = time(0, 0)
    end: time = time(23, 59)

    def contains(self, moment: datetime) -> bool:
        return self.start <= moment.time().replace(second=0, tzinfo=None) <= self.end

    def __str__(self) -> str:
        return f"{self.start:%H:%M}-{self.end:%H:%M}"

    @classmethod
    def parse(cls, text: str) -> "Window":
        part = PARTS.get(normalise(text))
        pieces = list(part) if part else text.split("-")
        if len(pieces) != 2:
            raise UsageError(f"{text!r} is not a time window. Use 16:00-21:00 or morning, afternoon, night, any.")
        window = cls(parse_time(pieces[0].strip()), parse_time(pieces[1].strip()))
        if window.start > window.end:
            raise UsageError(f"The window {text!r} ends before it starts.")
        return window


@dataclass(frozen=True)
class Rule:
    weekday: int
    window: Window

    @classmethod
    def parse(cls, text: str) -> "Rule":
        day, _, window = text.partition("@")
        weekday = DAYS.get(normalise(day))
        if weekday is None:
            raise UsageError(f"{day!r} is not a day of the week. Use fri@16:00-21:00 or viernes@tarde.")
        return cls(weekday, Window.parse(window or "any"))

    def __str__(self) -> str:
        return f"{calendar.day_abbr[self.weekday].lower()}@{self.window}"


def month_range(text: str) -> tuple[date, date]:
    match = re.fullmatch(r"(\d{4})-(\d{2})", text)
    if not match or not 1 <= int(match[2]) <= 12:
        raise UsageError(f"{text!r} is not a month. Use YYYY-MM.")
    year, month = int(match[1]), int(match[2])
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def expand(out: Rule, back: Rule | None, start: date, end: date) -> list[tuple[date, date | None]]:
    if end < start:
        raise UsageError("The end date is before the start date.")
    day = max(start, today())
    day += timedelta(days=(out.weekday - day.weekday()) % 7)
    trips = []
    while day <= end:
        ret = day + timedelta(days=(back.weekday - out.weekday) % 7) if back else None
        trips.append((day, ret))
        day += timedelta(days=7)
    return trips
