from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict, cast

from trenes.core.errors import UsageError

VERSION = 1

Direction = Literal["out", "back"]
Booking = dict[str, Any]


class Check(TypedDict):
    status: str
    message: str | None


class Trip(TypedDict):
    n: int
    out: str
    back: str | None
    skip: bool
    pins: dict[Direction, str]
    trains: dict[Direction, list[dict[str, Any]]]
    checks: dict[Direction, dict[str, Check]]
    bookings: list[Booking]
    auto_pins: NotRequired[list[Direction]]
    no_limit: NotRequired[list[Direction]]


class FlexibleSearch(TypedDict):
    days: int
    operators: list[str]


class Saving(TypedDict, total=False):
    cents: int
    percent: float


class WatchSettings(TypedDict, total=False):
    target_cents: int
    saving: Saving | None
    lows: bool
    flexible: int
    base: dict[str, dict[str, Any]]
    alerted: dict[str, dict[str, Any]]
    offered: dict[str, dict[str, Any]]


class Plan(TypedDict):
    version: int
    name: str
    origin: str
    destination: str
    out: str
    back: str | None
    people: list[str]
    adults: int
    max_price_cents: int | None
    prefer: str
    operators: list[str]
    trips: list[Trip]
    created: NotRequired[str]
    cards: NotRequired[list[str | None]]
    children: NotRequired[int]
    babies: NotRequired[int]
    kid_people: NotRequired[list[str]]
    direct: NotRequired[bool]
    arrive_by: NotRequired[str | None]
    flexible: NotRequired[FlexibleSearch]
    budget_cents: NotRequired[int | None]
    profile: NotRequired[str | None]
    watch: NotRequired[WatchSettings]


def kids_of(plan: Plan) -> tuple[int, int]:
    return plan.get("children", 0), plan.get("babies", 0)


def with_kids(cards: list[str | None] | None, children: int, babies: int) -> list[str | None] | None:
    if not (children or babies):
        return cards
    return [*(cards or []), *["niño"] * children, *["bebé"] * babies]


def check_status(trip: Trip, direction: Direction, operator: str, missing: str = "not_checked") -> str:
    check = trip["checks"][direction].get(operator)
    return check["status"] if check else missing


def _is_text(value: object) -> bool:
    return isinstance(value, str)


def _is_count(value: object) -> bool:
    return type(value) is int and value > 0


def _is_day(value: object) -> bool:
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _is_number(value: object) -> bool:
    return type(value) is int and value >= 0


def _is_list(value: object, inside: Callable[[object], bool]) -> bool:
    return isinstance(value, list) and all(map(inside, value))


def _is_optional_text(value: object) -> bool:
    return value is None or isinstance(value, str)


def _is_train(value: object) -> bool:
    return isinstance(value, dict) and all(isinstance(value.get(k), str) for k in ("key", "operator", "departure", "arrival"))


def _are_checks(value: object) -> bool:
    return isinstance(value, dict) and all(isinstance(c, dict) and isinstance(c.get("status"), str) for c in value.values())


PLAN_FIELDS: dict[str, Callable[[object], bool]] = {
    "name": _is_text, "origin": _is_text, "destination": _is_text, "out": _is_text, "back": _is_optional_text,
    "people": lambda v: _is_list(v, _is_text), "adults": _is_count,
    "max_price_cents": lambda v: v is None or type(v) is int, "prefer": _is_text,
    "operators": lambda v: _is_list(v, _is_text), "trips": lambda v: _is_list(v, lambda t: isinstance(t, dict)),
}
TRIP_FIELDS: dict[str, Callable[[object], bool]] = {
    "n": _is_count, "out": _is_day, "back": lambda v: v is None or _is_day(v), "skip": lambda v: isinstance(v, bool),
    "pins": lambda v: isinstance(v, dict), "trains": lambda v: isinstance(v, dict), "checks": lambda v: isinstance(v, dict),
    "bookings": lambda v: _is_list(v, lambda b: isinstance(b, dict)),
}


def _wrong_field(raw: dict[str, Any]) -> str | None:
    for name, valid in PLAN_FIELDS.items():
        if name not in raw or not valid(raw[name]):
            return name
    if "cards" in raw and not _is_list(raw["cards"], _is_optional_text):
        return "cards"
    for name in ("children", "babies"):
        if name in raw and not _is_number(raw[name]):
            return name
    if "kid_people" in raw and not _is_list(raw["kid_people"], _is_text):
        return "kid_people"
    for index, trip in enumerate(raw["trips"], 1):
        for name, valid in TRIP_FIELDS.items():
            if name not in trip or not valid(trip[name]):
                return f"trips[{index}].{name}"
        for way in ("out", "back") if trip["back"] else ("out",):
            if not _is_list(trip["trains"].get(way), _is_train):
                return f"trips[{index}].trains.{way}"
            if not _are_checks(trip["checks"].get(way)):
                return f"trips[{index}].checks.{way}"
    return None


def read_plan(raw: object, path: Path) -> Plan:
    if not isinstance(raw, dict):
        raise UsageError(f"{path} no es un plan de trenes.")
    version = raw.get("version")
    if type(version) is int and version > VERSION:
        raise UsageError(f"{path} es de una versión más nueva de trenes. Actualiza trenes para abrir este plan.")
    if wrong := "version" if type(version) is not int or version != VERSION else _wrong_field(raw):
        raise UsageError(f"{path} está dañado: falta {wrong!r} o no es válido.")
    return cast(Plan, raw)
