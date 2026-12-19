import copy
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import product

from trenes.core import schedule
from trenes.core.errors import UsageError
from trenes.core.models import SearchResult, known
from trenes.core.plans import Check, Direction, Plan, Trip
from trenes.core.schedule import parse_day
from trenes.planning import optimizer, planner
from trenes.storage import cache

MAX_DAYS = 3
CENTS_PER_DAY = 1500


@dataclass(frozen=True)
class Option:
    trip: Trip
    choice: optimizer.Choice
    moved: int
    adults: int

    @property
    def n(self) -> int:
        return self.trip["n"]

    @property
    def days(self) -> tuple[str, str | None]:
        return self.trip["out"], self.trip["back"]

    @property
    def total_cents(self) -> int:
        return self.choice.total_cents

    @property
    def discomfort(self) -> int:
        return self.choice.discomfort + self.moved * CENTS_PER_DAY * self.adults

    @property
    def score(self) -> int:
        return self.total_cents + self.discomfort


@dataclass
class TripOptions:
    trip: Trip
    current: Option | None
    options: list[Option]

    def saving(self, option: Option) -> int | None:
        return self.current.total_cents - option.total_cents if self.current else None

    def is_current(self, option: Option) -> bool:
        return self.current is not None and (option.days, option.choice.trains) == (self.current.days, self.current.choice.trains)

    def by_days(self) -> list[Option]:
        groups: dict[tuple, list[Option]] = {}
        for option in self.options:
            if not self.is_current(option):
                groups.setdefault(option.days, []).append(option)
        found = []
        for group in groups.values():
            cheaper = [o for o in group if self.current and o.total_cents < self.current.total_cents]
            found.append(min(cheaper or group, key=lambda o: (o.score, o.total_cents)))
        return sorted(found, key=lambda o: (o.total_cents, o.score))

    def is_worth_it(self, option: Option) -> bool:
        return self.current is None or option.total_cents < self.current.total_cents and option.score < self.current.score

    def suggestions(self) -> list[Option]:
        good = sorted((o for o in self.by_days() if self.is_worth_it(o)), key=lambda o: o.score)
        return [next(o for o in good if bool(o.moved) == kind) for kind in (True, False)
                if any(bool(o.moved) == kind for o in good)]


@dataclass
class Combination:
    options: list[Option]
    total_cents: int
    saving_cents: int
    complete: bool
    budget_cents: int | None

    @property
    def fits(self) -> bool:
        return self.budget_cents is None or self.total_cents <= self.budget_cents


def _span(trip: Trip) -> tuple[str, str]:
    return trip["out"], trip["back"] or trip["out"]


def _overlap(a: tuple[str, str], b: tuple[str, str]) -> bool:
    return a[0] <= b[1] and b[0] <= a[1]


def _variants(trip: Trip, margin: int, others: list[Trip]) -> list[dict[Direction, str]]:
    free = planner.free_directions(trip)
    today = schedule.today()
    if not free or any(parse_day(known(trip[d])) < today for d in free):
        return []
    found = []
    for shifts in product(range(-margin, margin + 1), repeat=len(free)):
        days = {d: parse_day(known(trip[d])) + timedelta(days=s) for d, s in zip(free, shifts)}
        out = days.get("out", parse_day(trip["out"]))
        back = days.get("back", parse_day(trip["back"])) if trip["back"] else None
        if min(days.values()) < today or back and (back < out or back == out and trip["back"] != trip["out"]):
            continue
        span = out.isoformat(), (back or out).isoformat()
        if any(shifts) and any(_overlap(span, _span(t)) for t in others):
            continue
        found.append({d: day.isoformat() for d, day in days.items()})
    return found


def _moved(plan: Plan, trip: Trip, days: dict[Direction, str],
           pool: dict[tuple[Direction, str], list[SearchResult]]) -> Trip:
    new = trip.copy()
    new["pins"], new["trains"], new["checks"] = dict(trip["pins"]), dict(trip["trains"]), dict(trip["checks"])
    auto = new.pop("auto_pins", [])
    for direction in auto:
        new["pins"].pop(direction, None)
    changed = [d for d, day in days.items() if day != trip[d]]
    for direction in changed:
        results = pool[direction, days[direction]]
        new[direction] = days[direction]
        new["pins"].pop(direction, None)
        new["trains"][direction] = [t.to_dict() for r in results for t in r.trains]
        checks: dict[str, Check] = {o: {"status": "not_checked", "message": None} for o in plan["operators"]}
        for r in results:
            checks[r.operator] = {"status": r.status, "message": r.message}
        new["checks"][direction] = checks
    new["no_limit"] = [d for d in trip.get("no_limit", []) if d not in (*changed, *auto)]
    return new


def _current(plan: Plan, trip: Trip) -> Option | None:
    bookings = planner.pending_bookings(trip)
    keys = {d: key for b in bookings for d, key in b["trains"].items()}
    trains = [t for d, key in keys.items() if (t := planner.train_of(trip, d, key))]
    if set(keys) != set(planner.free_directions(trip)) or len(trains) != len(keys):
        return None
    minutes, changes = sum(t.minutes for t in trains), sum(t.changes for t in trains)
    return Option(trip, optimizer.Choice(
        trip["n"], keys, sum(b["total_cents"] for b in bookings), minutes, changes, len(bookings),
        optimizer.discomfort(minutes, changes, len(bookings), plan["adults"]), any(t.estimated for t in trains)),
        0, plan["adults"])


def explore(plan: Plan, margin: int, operators: list[str], progress=lambda text: None, fresh: bool = False,
            stats: cache.Stats | None = None) -> tuple[list[TripOptions], list[str]]:
    if not 0 <= margin <= MAX_DAYS:
        raise UsageError(f"El margen es de 0 a {MAX_DAYS} días.")
    active = [t for t in plan["trips"] if not t["skip"]]
    variants = {t["n"]: _variants(t, margin, [o for o in active if o is not t]) for t in active}
    wanted = list(dict.fromkeys((d, day) for t in active for days in variants[t["n"]] for d, day in days.items()
                                if day != t[d]))
    jobs: list[tuple[planner.Days, list[Direction]]] = [({d: day}, [d]) for d, day in wanted]
    found = planner.search_trips(plan, jobs, operators, progress, fresh, stats) if jobs else []
    pool = {(d, day): results[d] for (d, day), results in zip(wanted, found)}
    failed = [f"{planner.DIRECTION_WORDS[d]} {schedule.day_text(parse_day(day))} ({r.operator}: {r.message or r.status})"
              for (d, day), results in pool.items() for r in results if r.status not in planner.VALID_STATUS]
    explored = []
    for trip in active:
        options = []
        for days in variants[trip["n"]]:
            new = _moved(plan, trip, days, pool)
            front = optimizer.front(plan, new)
            if isinstance(front, list):
                moved = sum(abs((date.fromisoformat(day) - date.fromisoformat(known(trip[d]))).days) for d, day in days.items())
                options += [Option(new, choice, moved, plan["adults"]) for choice in front]
        explored.append(TripOptions(trip, _current(plan, trip), options))
    return explored, failed


def _compatible(explored: list[TripOptions]) -> dict[int, list[Option]]:
    ordered = sorted(explored, key=lambda x: _span(x.trip))
    allowed, last = {}, ""
    for item in ordered:
        kept = [o for o in item.options if not o.moved or _span(o.trip)[0] > last]
        allowed[item.trip["n"]] = kept
        last = max([last, _span(item.trip)[1], *(_span(o.trip)[1] for o in kept)])
    return allowed


def combine(plan: Plan, explored: list[TripOptions], budget_cents: int | None = None) -> Combination:
    allowed = _compatible(explored)
    locked = sum(b["total_cents"] for x in explored for b in planner.locked_bookings(x.trip))
    items = [(x, sorted([*allowed[x.trip["n"]], *([x.current] if x.current else [])],
                        key=lambda o: (o.total_cents, o.discomfort))) for x in explored]
    items = [(x, options) for x, options in items if options]
    chosen = [min([o for o in options if o is x.current or x.is_worth_it(o)], key=lambda o: o.score)
              for x, options in items]
    if budget_cents is not None and locked + sum(o.total_cents for o in chosen) > budget_cents:
        fronts = []
        for _, options in items:
            front: list[Option] = []
            for option in options:
                if not front or option.discomfort < front[-1].discomfort:
                    front.append(option)
            fronts.append(front)
        chosen = optimizer.solve(fronts, budget_cents - locked)
    changed = [(x, o) for (x, _), o in zip(items, chosen) if not x.is_current(o)]
    pending = [x for x in explored if planner.free_directions(x.trip)]
    return Combination([o for _, o in changed], locked + sum(o.total_cents for o in chosen),
                       sum(x.saving(o) or 0 for x, o in changed), len(chosen) == len(pending), budget_cents)


def find(item: TripOptions, out: date | None, back: date | None) -> Option:
    days = (out.isoformat() if out else item.trip["out"], back.isoformat() if back else item.trip["back"])
    for option in item.by_days():
        if option.days == days:
            return option
    raise UsageError("No hay otra opción con esas fechas. Mira las opciones sin --aplicar.")


def apply(plan: Plan, options: list[Option]) -> None:
    for option in options:
        new = copy.deepcopy(option.trip)
        for direction, key in option.choice.trains.items():
            if new["pins"].get(direction) != key:
                new["pins"][direction] = key
                new["auto_pins"] = [*new.get("auto_pins", []), direction]
        planner.choose(plan, new)
        plan["trips"] = [new if t["n"] == new["n"] else t for t in plan["trips"]]
