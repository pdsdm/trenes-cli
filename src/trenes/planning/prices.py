from dataclasses import dataclass
from datetime import date, timedelta

from trenes.core import schedule
from trenes.core.errors import UsageError
from trenes.core.models import OPERATORS, SearchResult, Train
from trenes.core.schedule import Window
from trenes.core.stations import Station, iryo_serves, ouigo_serves
from trenes.planning import planner
from trenes.storage import cache

PRIORITY = ("price", "failed", "not_checked", "sold_out", "no_trains", "not_served")


@dataclass(frozen=True)
class Quote:
    operator: str
    status: str
    train: Train | None = None
    message: str | None = None
    fetched_at: str | None = None
    cached: bool = False

    @property
    def total_cents(self) -> int | None:
        return self.train.cents if self.train else None

    def to_dict(self) -> dict:
        return {"operator": self.operator, "status": self.status, "total_cents": self.total_cents,
                "estimated": bool(self.train and self.train.estimated), "message": self.message,
                "fetched_at": self.fetched_at, "cached": self.cached,
                "train": self.train.to_dict() if self.train else None}


@dataclass(frozen=True)
class DayPrice:
    day: date
    quotes: list[Quote]

    @property
    def best(self) -> Quote | None:
        return min((q for q in self.quotes if q.train), key=lambda q: q.total_cents or 0, default=None)

    @property
    def status(self) -> str:
        asked = [q for q in self.quotes if q.status != "not_checked" or q.message]
        return min((q.status for q in asked or self.quotes), key=PRIORITY.index)

    def quote(self, operator: str) -> Quote:
        return next(q for q in self.quotes if q.operator == operator)

    def to_dict(self) -> dict:
        return {"date": self.day.isoformat(), "status": self.status,
                "total_cents": self.best.total_cents if self.best else None,
                "estimated": bool(self.best and self.best.train and self.best.train.estimated),
                "operators": [q.to_dict() for q in self.quotes]}


def days_of(month: str, weekdays: list[int] | None = None) -> list[date]:
    first, last = schedule.month_range(month)
    first = max(first, schedule.today())
    if first > last:
        raise UsageError("Ese mes ya ha pasado.")
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    days = [d for d in days if weekdays is None or d.weekday() in weekdays]
    if not days:
        raise UsageError("Ya no quedan esos días de la semana en ese mes.")
    return days


def quote(result: SearchResult, direct: bool = False) -> Quote:
    trains = [t for t in result.trains if not (direct and t.changes)]
    priced = [t for t in trains if t.cheapest]
    if result.status == "ok":
        status = "price" if priced else "sold_out" if trains else "no_trains"
    else:
        status = result.status if result.status in planner.VALID_STATUS else "failed"
    best = min(priced, key=lambda t: (t.cents, t.minutes, t.leaves), default=None)
    return Quote(result.operator, status, best, result.message, result.fetched_at, result.cached)


def _not_asked(operator: str, origin: Station, destination: Station) -> Quote:
    served = {"ouigo": ouigo_serves, "iryo": iryo_serves}.get(operator, lambda a, b: True)(origin, destination)
    return Quote(operator, "not_checked" if served else "not_served")


def month_prices(origin: Station, destination: Station, days: list[date], window: Window, cards: list[str | None],
                 operators: list[str], direct: bool = False, progress=lambda text: None, fresh: bool = False,
                 stats: cache.Stats | None = None, keep=lambda trains: None, children: int = 0,
                 babies: int = 0) -> list[DayPrice]:
    requests = [planner.Request(origin, destination, day, None, window, Window(), cards, children, babies)
                for day in days]
    found = planner.search(requests, operators, progress, fresh, stats, stop_when_blocked=True)
    keep([(origin.code, destination.code, t) for results in found for r in results["out"] for t in r.trains])
    rows = []
    for day, results in zip(days, found):
        quotes = {r.operator: quote(r, direct) for r in results["out"]}
        rows.append(DayPrice(day, [quotes.get(o) or _not_asked(o, origin, destination) for o in OPERATORS]))
    return rows


def needs_iryo(rows: list[DayPrice]) -> list[DayPrice]:
    return [r for r in rows if r.quote("iryo").status in ("not_checked", "failed")]


def replace_iryo(rows: list[DayPrice], new: list[DayPrice]) -> list[DayPrice]:
    fresh = {r.day: r.quote("iryo") for r in new}
    return [DayPrice(r.day, [fresh.get(r.day, q) if q.operator == "iryo" else q for q in r.quotes]) for r in rows]


def cheapest(rows: list[DayPrice]) -> list[DayPrice]:
    low = min((r.best.total_cents or 0 for r in rows if r.best), default=None)
    return [r for r in rows if r.best and r.best.total_cents == low]
