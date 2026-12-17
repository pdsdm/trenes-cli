from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from . import cache, discounts, planner, schedule, store
from .errors import UsageError
from .models import OPERATORS, SearchResult, Train
from .schedule import Window
from .stations import Station, iryo_serves, ouigo_serves

COPY_VALID_FOR = timedelta(hours=12)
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
        return self.train.cheapest.total_cents if self.train else None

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
        return min((q for q in self.quotes if q.train), key=lambda q: q.total_cents, default=None)

    @property
    def status(self) -> str:
        asked = [q for q in self.quotes if q.status != "not_checked" or q.message]
        return min((q.status for q in asked or self.quotes), key=PRIORITY.index)

    def quote(self, operator: str) -> Quote:
        return next(q for q in self.quotes if q.operator == operator)

    def to_dict(self) -> dict:
        return {"date": self.day.isoformat(), "status": self.status,
                "total_cents": self.best.total_cents if self.best else None,
                "estimated": bool(self.best and self.best.train.estimated),
                "operators": [q.to_dict() for q in self.quotes]}


def days_of(month: str) -> list[date]:
    first, last = schedule.month_range(month)
    first = max(first, schedule.today())
    if first > last:
        raise UsageError("Ese mes ya ha pasado.")
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


def quote(result: SearchResult, direct: bool = False) -> Quote:
    trains = [t for t in result.trains if not (direct and t.changes)]
    priced = [t for t in trains if t.cheapest]
    if result.status == "ok":
        status = "price" if priced else "sold_out" if trains else "no_trains"
    else:
        status = result.status if result.status in planner.VALID_STATUS else "failed"
    best = min(priced, key=lambda t: (t.cheapest.total_cents, t.minutes, t.leaves), default=None)
    return Quote(result.operator, status, best, result.message, result.fetched_at, result.cached)


def _not_asked(operator: str, origin: Station, destination: Station) -> Quote:
    served = {"ouigo": ouigo_serves, "iryo": iryo_serves}.get(operator, lambda a, b: True)(origin, destination)
    return Quote(operator, "not_checked" if served else "not_served")


def month_prices(origin: Station, destination: Station, days: list[date], window: Window, cards: list[str | None],
                 operators: list[str], direct: bool = False, progress=lambda text: None, fresh: bool = False,
                 stats: cache.Stats | None = None) -> list[DayPrice]:
    requests = [planner.Request(origin, destination, day, None, window, Window(), cards) for day in days]
    found = planner.search(requests, operators, progress, fresh, stats, stop_when_blocked=True)
    rows = []
    for day, results in zip(days, found):
        quotes = {r.operator: quote(r, direct) for r in results["out"]}
        rows.append(DayPrice(day, [quotes.get(o) or _not_asked(o, origin, destination) for o in OPERATORS]))
    return rows


def _copies() -> dict[str, dict]:
    oldest = datetime.now(timezone.utc) - COPY_VALID_FOR
    saved = store.read_json(store.home() / "iryo.json", {})
    return {k: v for k, v in saved.items() if datetime.fromisoformat(v["fetched_at"]) > oldest}


def _copy_key(origin: Station, destination: Station, day: date) -> str:
    return f"{origin.code}:{destination.code}:{day.isoformat()}"


def save_copy(origin: Station, destination: Station, day: date, trains: list[Train]) -> None:
    copy = {"fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "trains": [t.to_dict() for t in trains]}
    store.write_json(store.home() / "iryo.json", {**_copies(), _copy_key(origin, destination, day): copy})


def add_copies(rows: list[DayPrice], origin: Station, destination: Station, window: Window,
               cards: list[str | None]) -> list[DayPrice]:
    copies, found = _copies(), []
    for row in rows:
        copy = copies.get(_copy_key(origin, destination, row.day))
        if copy:
            trains = [t for t in map(Train.from_dict, copy["trains"]) if window.contains(t.leaves)]
            for train in trains:
                for fare in train.fares:
                    fare.total_cents *= len(cards)
                train.estimated = len(cards) > 1
                discounts.estimate(train, cards, discounts.is_abroad(origin, destination))
            fresh = quote(SearchResult("iryo", row.day, "ok" if trains else "no_trains", trains,
                                       fetched_at=copy["fetched_at"]))
            row = DayPrice(row.day, [fresh if q.operator == "iryo" else q for q in row.quotes])
        found.append(row)
    return found


def cheapest(rows: list[DayPrice]) -> list[DayPrice]:
    low = min((r.best.total_cents for r in rows if r.best), default=None)
    return [r for r in rows if r.best and r.best.total_cents == low]
