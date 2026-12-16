from datetime import datetime, timezone

from . import planner, store
from .errors import UsageError
from .models import Train
from .operators import iryo, ouigo, renfe
from .schedule import parse_day

STATES = ("planned", "opened", "paid", "failed", "unknown")


def set_state(plan: dict, booking: dict, state: str, locator: str | None = None) -> None:
    booking["state"] = state
    booking["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if locator:
        booking["locator"] = locator
    planner.save(plan)


def trains_of(trip: dict, booking: dict) -> dict[str, Train | None]:
    return {d: planner.train_of(trip, d, key) for d, key in booking["trains"].items()}


def recheck(plan: dict, trip: dict, booking: dict) -> int | None:
    if booking["operator"] == "iryo":
        return booking["total_cents"]
    results = planner.search([planner.request_for(plan, trip)], [booking["operator"]])[0]
    total = 0
    for direction, key in booking["trains"].items():
        result = results[direction][0]
        if result.status not in ("ok", "no_trains"):
            raise UsageError(f"The price check failed: {result.message or result.status}")
        train = next((t for t in result.trains if t.key == key), None)
        if train is None or train.cheapest is None:
            return None
        trip["trains"][direction] = [train.to_dict() if t["key"] == key else t for t in trip["trains"][direction]]
        total += train.cheapest.total_cents
    return total


def limit_cents(plan: dict, trip: dict, booking: dict) -> int | None:
    if plan["max_price_cents"] is None or any(d in trip["pins"] for d in booking["trains"]):
        return None
    return plan["max_price_cents"] * plan["adults"] * len(booking["trains"])


def link(plan: dict, trip: dict, booking: dict, with_names: bool = True) -> tuple[str, str]:
    origin, destination = planner.stations(plan)
    trains = trains_of(trip, booking)
    reverse = list(trains) == ["back"]
    if reverse:
        origin, destination = destination, origin
    day = parse_day(trip["back"] if reverse else trip["out"])
    back = parse_day(trip["back"]) if len(trains) == 2 else None
    first = trains["back" if reverse else "out"]
    if booking["operator"] == "ouigo":
        people = store.people()
        travellers = [people.get(p, {}) for p in plan["people"]] if with_names else []
        travellers += [{}] * (plan["adults"] - len(travellers))
        url = ouigo.link(origin, destination, day, back, travellers, first, trains.get("back") if back else None)
        return url, "The link selects the trains and the cheapest fare. Check the page before you pay."
    if booking["operator"] == "iryo":
        return iryo.link(origin, destination, day, plan["adults"]), "Select the train on the page."
    return renfe.link(origin, destination, day, back)
