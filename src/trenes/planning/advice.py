from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import date, datetime

from trenes.core import schedule
from trenes.core.models import Train
from trenes.core.plans import Direction, Plan, kids_of, with_kids
from trenes.planning import planner
from trenes.storage import history

MIN_TRAINS = 10
MIN_DAYS = 5
MARGIN = 10
SCOPES = (("lead", "weekday", "part"), ("lead", "weekday"), ("lead", "part"), ("lead",), ())


@dataclass(frozen=True)
class Reference:
    scope: tuple[str, ...]
    median_cents: int
    lowest_cents: int
    trains: int
    days: int
    observations: int
    first_seen: date
    last_seen: date


@dataclass(frozen=True)
class Advice:
    trip: int
    direction: Direction
    train: Train
    verdict: str
    percent: int | None
    trains: int
    days: int
    reference: Reference | None

    def to_dict(self) -> dict:
        reference = asdict(self.reference) | {"first_seen": self.reference.first_seen.isoformat(),
                                              "last_seen": self.reference.last_seen.isoformat(),
                                              } if self.reference else None
        return {"trip": self.trip, "direction": self.direction, "train": self.train.to_dict(),
                "current_cents": self.train.cents, "estimated": self.train.estimated,
                "verdict": self.verdict, "percent": self.percent, "trains": self.trains, "days": self.days,
                "reference": reference}


def seen_at(train: Train) -> datetime:
    return datetime.fromisoformat(train.fetched_at) if train.fetched_at else datetime.now(schedule.MADRID)


def part_of(leaves: datetime) -> str:
    return "mañana" if leaves.hour < 14 else "tarde" if leaves.hour < 21 else "noche"


def _facts(leaves: datetime, seen: datetime) -> dict:
    return {"lead": history.lead(leaves.date(), seen), "weekday": leaves.weekday(), "part": part_of(leaves)}


def enough(rows: list[history.Seen]) -> bool:
    return len({r.train for r in rows}) >= MIN_TRAINS and len({r.leaves.date() for r in rows}) >= MIN_DAYS


def _reference(rows: list[history.Seen], scope: tuple[str, ...]) -> Reference:
    trains = defaultdict(list)
    for row in rows:
        trains[row.train].append(row.cents)
    seen = [row.observed.date() for row in rows]
    return Reference(scope, history.typical(trains), min(row.cents for row in rows), len(trains),
                     len({row.leaves.date() for row in rows}), len(rows), min(seen), max(seen))


def judge(number: int, direction: Direction, train: Train, seen: datetime, rows: list[history.Seen]) -> Advice:
    rows = [r for r in rows if r.estimated == train.estimated]
    trains, days = len({r.train for r in rows}), len({r.leaves.date() for r in rows})
    mine = _facts(train.leaves, seen)
    facts = [(row, _facts(row.leaves, row.observed)) for row in rows]
    for scope in SCOPES:
        chosen = [row for row, fact in facts if all(fact[k] == mine[k] for k in scope)]
        if enough(chosen):
            found = _reference(chosen, scope)
            gap = (train.cents - found.median_cents) * 100 / found.median_cents if found.median_cents else 0
            verdict = "low" if gap <= -MARGIN else "high" if gap >= MARGIN else "normal"
            return Advice(number, direction, train, verdict, round(gap), trains, days, found)
    return Advice(number, direction, train, "insufficient", None, trains, days, None)


def for_plan(plan: Plan, only: int | None = None) -> list[Advice]:
    cards, known, found = with_kids(plan.get("cards"), *kids_of(plan)), {}, []
    for trip in plan["trips"]:
        if trip["skip"] or only not in (None, trip["n"]):
            continue
        legs = {d: key for booking in planner.pending_bookings(trip) for d, key in booking["trains"].items()}
        for direction in planner.DIRECTIONS:
            train = planner.train_of(trip, direction, legs[direction]) if direction in legs else None
            if not train or not train.cheapest or train.leaves.date() < schedule.today():
                continue
            place = direction, train.operator
            if place not in known:
                known[place] = history.seen(*history.route_of(plan, direction), train.operator, plan["adults"], cards)
            found.append(judge(trip["n"], direction, train, seen_at(train), known[place]))
    return found
