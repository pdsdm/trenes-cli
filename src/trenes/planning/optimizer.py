from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import date, datetime, time
from operator import itemgetter
from typing import Protocol

from trenes.core.errors import UsageError
from trenes.core.models import Train, known
from trenes.core.plans import Direction, Plan, Trip
from trenes.core.schedule import parse_day
from trenes.planning import planner


class Priced(Protocol):
    @property
    def total_cents(self) -> int: ...

    @property
    def discomfort(self) -> int: ...


@dataclass(frozen=True)
class Choice:
    n: int
    trains: dict[Direction, str]
    total_cents: int
    minutes: int
    changes: int
    payments: int
    discomfort: int
    estimated: bool


@dataclass(frozen=True)
class Missing:
    n: int
    reason: str
    directions: tuple[Direction, ...] = ()


@dataclass
class Outcome:
    budget_cents: int | None
    locked_cents: int
    choices: list[Choice]
    missing: list[Missing] = field(default_factory=list)
    trips: int = 0

    @property
    def complete(self) -> bool:
        return not self.missing

    @property
    def priced(self) -> int:
        return self.trips - len(self.missing)

    @property
    def total_cents(self) -> int:
        return self.locked_cents + sum(c.total_cents for c in self.choices)

    @property
    def minutes(self) -> int:
        return sum(c.minutes for c in self.choices)

    @property
    def changes(self) -> int:
        return sum(c.changes for c in self.choices)

    @property
    def payments(self) -> int:
        return sum(c.payments for c in self.choices)

    @property
    def discomfort(self) -> int:
        return sum(c.discomfort for c in self.choices)

    @property
    def estimated(self) -> bool:
        return any(c.estimated for c in self.choices)

    @property
    def short_cents(self) -> int:
        return 0 if self.budget_cents is None else max(0, self.total_cents - self.budget_cents)

    @property
    def fits(self) -> bool:
        return not self.short_cents

    def to_dict(self) -> dict:
        return {"budget_cents": self.budget_cents, "total_cents": self.total_cents, "locked_cents": self.locked_cents,
                "short_cents": self.short_cents, "fits": self.fits if self.complete or not self.fits else None,
                "complete": self.complete, "coverage": {"trips": self.trips, "priced": self.priced}, "estimated": self.estimated,
                "minutes": self.minutes, "changes": self.changes, "payments": self.payments,
                "trips": [{"n": c.n, "trains": c.trains, "total_cents": c.total_cents, "minutes": c.minutes,
                           "changes": c.changes, "payments": c.payments, "estimated": c.estimated}
                          for c in self.choices],
                "missing": [{"n": m.n, "reason": m.reason, "directions": list(m.directions)} for m in self.missing]}


def _in_time(trip: Trip, direction: Direction, train: Train, limit: time | None) -> bool:
    if limit is None:
        return True
    arrives = train.arrives
    return arrives <= datetime.combine(parse_day(known(trip[direction])), limit, arrives.tzinfo)


def discomfort(minutes: int, changes: int, payments: int, adults: int) -> int:
    return ((minutes * planner.CENTS_PER_HOUR // 60 + changes * planner.CENTS_PER_CHANGE) * adults
            + payments * planner.CENTS_PER_BOOKING)


def front(plan: Plan, trip: Trip, arrive_by: dict[str, time] | None = None) -> list[Choice] | Missing:
    arrive_by = arrive_by or {}
    ways = planner.free_directions(trip)
    sides = []
    reasons: dict[Direction, str] = {}

    def note(way: Direction, reason: str) -> None:
        extra = planner.unchecked(plan, trip, way)
        reasons[way] = reason if not extra or extra in reason else f"{reason}, {extra}"

    for way in ways:
        trains = planner.candidates(plan, trip, way)
        word = planner.DIRECTION_WORDS[way]
        if not trains:
            note(way, f"{word}: {planner.problem(plan, trip, way) or 'sin trenes'}")
            continue
        trains = [t for t in trains if _in_time(trip, way, t, arrive_by.get(way))]
        if not trains:
            note(way, f"{word}: ningún tren llega antes de las {arrive_by[way]:%H:%M}")
            continue
        trains = [t for t in trains if planner.connects(trip, way, t)]
        if not trains:
            note(way, "ninguna ida llega antes de que salga la vuelta" if way == "out"
                 else "ninguna vuelta sale después de que llegue la ida")
            continue
        sides.append([(t.cents, t.minutes, t.changes, t.operator, t.leaves, t.arrives, t)
                      for t in trains])
    if reasons:
        return Missing(trip["n"], "; ".join(reasons.values()), tuple(reasons))
    joint = {o for o in plan["operators"] if len(ways) == 2 and planner.one_booking(trip, o)}
    pairs: list[tuple[int, int, int, int, tuple[Train, ...]]]
    if len(ways) == 2:
        pairs = [(a[0] + b[0], a[1] + b[1], a[2] + b[2], 1 if a[3] == b[3] and a[3] in joint else 2, (a[6], b[6]))
                 for a in sides[0] for b in sides[1] if b[4] > a[5]]
    else:
        pairs = [(a[0], a[1], a[2], 1, (a[6],)) for a in sides[0]]
    if not pairs:
        return Missing(trip["n"], "ninguna vuelta sale después de que llegue la ida", tuple(ways))
    rated = [(cents, discomfort(minutes, changes, payments, plan["adults"]), minutes, changes, payments, trains)
             for cents, minutes, changes, payments, trains in pairs]
    rated.sort(key=itemgetter(0, 1))
    best: list[Choice] = []
    for cents, pain, minutes, changes, payments, legs in rated:
        if not best or pain < best[-1].discomfort:
            best.append(Choice(trip["n"], {d: t.key for d, t in zip(ways, legs)}, cents, minutes, changes, payments,
                                pain, any(t.estimated for t in legs)))
    return best


def _prepare(plan: Plan, arrive_by: dict[str, time] | None,
             since: date | None) -> tuple[int, list[list[Choice]], list[Missing]]:
    locked, fronts, missing = 0, [], []
    for trip in plan["trips"]:
        if trip["skip"]:
            continue
        locked += sum(b["total_cents"] for b in planner.locked_bookings(trip))
        free = planner.free_directions(trip)
        if not free or since and any(parse_day(known(trip[way])) < since for way in free):
            continue
        found = front(plan, trip, arrive_by)
        if isinstance(found, Missing):
            missing.append(found)
        else:
            fronts.append(found)
    return locked, fronts, missing


def _steps[T: Priced](front: list[T]) -> list[tuple[int, int]]:
    hull: list[T] = []
    for c in front:
        while len(hull) > 1:
            a, b = hull[-2:]
            if ((a.discomfort - b.discomfort) * (c.total_cents - b.total_cents)
                    > (b.discomfort - c.discomfort) * (b.total_cents - a.total_cents)):
                break
            hull.pop()
        hull.append(c)
    return [(b.total_cents - a.total_cents, a.discomfort - b.discomfort) for a, b in zip(hull, hull[1:])]


def _curves[T: Priced](fronts: list[list[T]]) -> list[tuple[list[int], list[int]]]:
    curves = [([0], [0])]
    steps: list[tuple[int, int]] = []
    base_cents = base_discomfort = 0
    for front in reversed(fronts):
        base_cents += front[0].total_cents
        base_discomfort += front[0].discomfort
        steps = sorted(steps + _steps(front), key=lambda s: s[0] / s[1])
        cents, discomfort = [base_cents], [base_discomfort]
        for cost, gain in steps:
            cents.append(cents[-1] + cost)
            discomfort.append(discomfort[-1] - gain)
        curves.append((cents, discomfort))
    return curves[::-1]


def solve[T: Priced](fronts: list[list[T]], room: int) -> list[T]:
    curves = _curves(fronts)
    if curves[0][0][0] > room:
        return [front[0] for front in fronts]
    states: list[tuple] = [(0, 0, None, None)]
    ceiling = curves[0][1][0]
    for front, (cents, discomfort) in zip(fronts, curves[1:]):
        options = [(c.total_cents, c.discomfort, c) for c in front]
        grown = [(s[0] + cost, s[1] + pain, s, c) for s in states for cost, pain, c in options
                 if s[0] + cost + cents[0] <= room]
        grown.sort(key=itemgetter(0, 1))
        bounded = []
        lowest = None
        for state in grown:
            if lowest is not None and state[1] >= lowest:
                continue
            lowest = state[1]
            left = room - state[0]
            at = bisect_right(cents, left) - 1
            reached = state[1] + discomfort[at]
            ceiling = min(ceiling, reached)
            if at + 1 < len(cents):
                reached -= (left - cents[at]) * (discomfort[at] - discomfort[at + 1]) // (cents[at + 1] - cents[at])
            bounded.append((reached, state))
        states = [state for bound, state in bounded if bound <= ceiling]
    state = min(states, key=itemgetter(1, 0))
    chosen = []
    while state[2] is not None:
        chosen.append(state[3])
        state = state[2]
    return chosen[::-1]


def _active(plan: Plan) -> int:
    return sum(not t["skip"] for t in plan["trips"])


def optimise(plan: Plan, budget_cents: int, arrive_by: dict[str, time] | None = None,
             since: date | None = None) -> Outcome:
    if budget_cents < 0:
        raise UsageError("El presupuesto no puede ser negativo.")
    locked, fronts, missing = _prepare(plan, arrive_by, since)
    return Outcome(budget_cents, locked, solve(fronts, budget_cents - locked), missing, _active(plan))


def frontier(plan: Plan, arrive_by: dict[str, time] | None = None, points: int = 5,
             since: date | None = None) -> list[Outcome]:
    if points < 1:
        raise UsageError("Pide al menos una alternativa.")
    locked, fronts, missing = _prepare(plan, arrive_by, since)
    low, high = sum(f[0].total_cents for f in fronts), sum(f[-1].total_cents for f in fronts)
    rooms = [low + (high - low) * i // max(points - 1, 1) for i in range(points)]
    found: list[Outcome] = []
    for room in rooms:
        outcome = Outcome(None, locked, solve(fronts, room), missing, _active(plan))
        if not found or outcome.total_cents != found[-1].total_cents:
            found.append(outcome)
    return found
