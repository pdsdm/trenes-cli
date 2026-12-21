import os
import sqlite3
from collections import defaultdict
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from statistics import median

from trenes.core.errors import TrenesError, UsageError
from trenes.core.models import OPERATORS, Train
from trenes.core.plans import Direction, Plan, kids_of, with_kids
from trenes.core.schedule import MADRID
from trenes.storage import store

SCHEMA = 1
BUSY_SECONDS = 10
DIRECTIONS: tuple[Direction, ...] = ("out", "back")
BUCKETS = (("0-3", 3), ("4-7", 7), ("8-14", 14), ("15-30", 30), ("31-60", 60), ("60+", None))
TABLE = """
CREATE TABLE observations (
    train TEXT NOT NULL,
    origin TEXT NOT NULL,
    destination TEXT NOT NULL,
    adults INTEGER NOT NULL,
    cards TEXT NOT NULL,
    observed TEXT NOT NULL,
    operator TEXT NOT NULL,
    departure_day TEXT NOT NULL,
    cents INTEGER NOT NULL,
    estimated INTEGER NOT NULL,
    PRIMARY KEY (train, origin, destination, adults, cards, observed)
) WITHOUT ROWID
"""
INDEX = "CREATE INDEX observations_route ON observations (origin, destination, adults, cards)"


@dataclass(frozen=True)
class Change:
    trip: int
    direction: Direction
    key: str
    first_cents: int
    previous_cents: int | None
    current_cents: int
    lowest_cents: int
    observations: int
    first_seen: datetime
    last_seen: datetime
    estimated: bool


@dataclass(frozen=True)
class Seen:
    train: str
    leaves: datetime
    observed: datetime
    cents: int
    estimated: bool


@dataclass(frozen=True)
class Bucket:
    days: str
    median_cents: int
    trains: int
    observations: int


@dataclass(frozen=True)
class OperatorSummary:
    operator: str
    lowest_cents: int
    median_cents: int
    trains: int
    observations: int
    estimated: bool
    buckets: list[Bucket] = field(default_factory=list)


def path() -> Path:
    return store.home() / "history.db"


def _prepare(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA:
        return
    db.execute("BEGIN IMMEDIATE")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version != SCHEMA:
        if version or db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
            raise UsageError(f"{path()} es de otra versión de trenes. Mueve el archivo a otro sitio para empezar un "
                             "historial nuevo.")
        db.execute(TABLE)
        db.execute(INDEX)
        db.execute(f"PRAGMA user_version = {SCHEMA}")
    db.execute("COMMIT")


@contextmanager
def _open():
    try:
        path().parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.close(os.open(path(), os.O_RDWR | os.O_CREAT, 0o600))
        path().chmod(0o600)
        with closing(sqlite3.connect(path(), timeout=BUSY_SECONDS, isolation_level=None)) as db:
            _prepare(db)
            yield db
    except sqlite3.OperationalError as error:
        if (error.sqlite_errorcode & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise TrenesError("Otro comando de trenes está usando el historial de precios. Prueba otra vez.") from None
        raise TrenesError(f"No puedo usar el historial de precios {path()}: {error}.") from None
    except sqlite3.DatabaseError:
        raise UsageError(f"{path()} está dañado. Mueve el archivo a otro sitio para empezar un historial "
                         "nuevo.") from None
    except OSError as error:
        raise TrenesError(f"No puedo abrir el historial de precios {path()}: {error.strerror}.") from None


def _mix(adults: int, cards: list[str | None] | None) -> str:
    return ",".join(sorted(card or "ninguno" for card in cards or [None] * adults))


def _stamp(moment: datetime) -> str:
    aware = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return aware.astimezone(timezone.utc).isoformat(timespec="seconds")


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(MADRID)


def route_of(plan: Plan, direction: Direction) -> tuple[str, str]:
    pair = plan["origin"], plan["destination"]
    return pair if direction == "out" else pair[::-1]


def record_plan(plan: Plan, checked_at: datetime | None = None) -> int:
    return record([(*route_of(plan, direction), Train.from_dict(raw)) for trip in plan["trips"]
                   for direction in DIRECTIONS for raw in trip["trains"].get(direction, [])],
                  plan["adults"], with_kids(plan.get("cards"), *kids_of(plan)), checked_at)


def record(trains: list[tuple[str, str, Train]], adults: int, cards: list[str | None] | None,
           checked_at: datetime | None = None) -> int:
    fallback, mix = checked_at or datetime.now(timezone.utc), _mix(adults, cards)
    rows = []
    for origin, destination, train in trains:
        if fare := train.cheapest:
            seen = datetime.fromisoformat(train.fetched_at) if train.fetched_at else fallback
            rows.append((train.key, origin, destination, adults, mix, _stamp(seen), train.operator,
                         train.leaves.date().isoformat(), fare.total_cents, train.estimated))
    if not rows:
        return 0
    with _open() as db:
        before = db.total_changes
        db.execute("BEGIN IMMEDIATE")
        db.executemany("INSERT OR IGNORE INTO observations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        db.execute("COMMIT")
        return db.total_changes - before


def series(train_key: str, adults: int, cards: list[str | None] | None, origin_code: str | None = None,
           destination_code: str | None = None) -> list[tuple[datetime, int]]:
    with _open() as db:
        rows = db.execute(
            "SELECT observed, cents FROM observations WHERE train = ? AND adults = ? AND cards = ? "
            "AND origin = coalesce(?, origin) AND destination = coalesce(?, destination) ORDER BY observed",
            (train_key, adults, _mix(adults, cards), origin_code, destination_code)).fetchall()
    return [(_moment(observed), cents) for observed, cents in rows]


def changes(plan: Plan) -> list[Change]:
    wanted = [(trip["n"], direction, key) for trip in plan["trips"] if not trip.get("skip")
              for booking in trip["bookings"] if booking["state"] == "planned"
              for direction, key in booking["trains"].items()]
    if not wanted:
        return []
    adults, mix = plan["adults"], _mix(plan["adults"], with_kids(plan.get("cards"), *kids_of(plan)))
    found = []
    with _open() as db:
        for number, direction, key in wanted:
            rows = db.execute(
                "SELECT observed, cents, estimated FROM observations WHERE train = ? AND origin = ? "
                "AND destination = ? AND adults = ? AND cards = ? ORDER BY observed",
                (key, *route_of(plan, direction), adults, mix)).fetchall()
            if not rows:
                continue
            prices = [cents for _, cents, _ in rows]
            previous = next((cents for cents in reversed(prices) if cents != prices[-1]), None)
            found.append(Change(number, direction, key, prices[0], previous, prices[-1], min(prices), len(prices),
                                _moment(rows[0][0]), _moment(rows[-1][0]), any(guess for *_, guess in rows)))
    return found


def _bucket(days: int) -> str | None:
    return next(name for name, last in BUCKETS if last is None or days <= last) if days >= 0 else None


def lead(departure: date, observed: datetime) -> str | None:
    return _bucket((departure - observed.astimezone(MADRID).date()).days)


def typical(trains: dict[str, list[int]]) -> int:
    return round(median(median(prices) for prices in trains.values()))


def seen(origin_code: str, destination_code: str, operator: str, adults: int,
         cards: list[str | None] | None) -> list[Seen]:
    with _open() as db:
        rows = db.execute(
            "SELECT train, observed, cents, estimated FROM observations "
            "WHERE origin = ? AND destination = ? AND adults = ? AND cards = ? AND operator = ?",
            (origin_code, destination_code, adults, _mix(adults, cards), operator)).fetchall()
    return [Seen(key, datetime.fromisoformat(key[-16:]), _moment(observed), cents, bool(estimated))
            for key, observed, cents, estimated in rows]


def route_summary(origin_code: str, destination_code: str, adults: int,
                  cards: list[str | None] | None) -> dict[str, OperatorSummary]:
    with _open() as db:
        rows = db.execute(
            "SELECT operator, train, departure_day, observed, cents, estimated FROM observations "
            "WHERE origin = ? AND destination = ? AND adults = ? AND cards = ?",
            (origin_code, destination_code, adults, _mix(adults, cards))).fetchall()
    summary = {}
    for operator in OPERATORS:
        mine = [row[1:] for row in rows if row[0] == operator]
        if not mine:
            continue
        trains = defaultdict(list)
        groups: defaultdict[str, defaultdict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
        for key, departure, observed, cents, _ in mine:
            trains[key].append(cents)
            if name := lead(date.fromisoformat(departure), _moment(observed)):
                groups[name][key].append(cents)
        buckets = [Bucket(name, typical(groups[name]), len(groups[name]), sum(map(len, groups[name].values())))
                   for name, _ in BUCKETS if name in groups]
        summary[operator] = OperatorSummary(operator, min(row[3] for row in mine), typical(trains), len(trains),
                                            len(mine), any(row[4] for row in mine), buckets)
    return summary


def prune(before: date) -> int:
    with _open() as db:
        return db.execute("DELETE FROM observations WHERE departure_day < ?", (before.isoformat(),)).rowcount
