from dataclasses import dataclass
from datetime import datetime, timezone

from trenes.core import discounts
from trenes.core.models import Train, euros
from trenes.core.schedule import parse_day
from trenes.operators import iryo, ouigo, renfe
from trenes.planning import planner
from trenes.storage import store

STATES = ("planned", "opened", "paid", "failed", "unknown")


def set_state(plan: dict, booking: dict, state: str, locator: str | None = None) -> None:
    booking["state"] = state
    booking["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if locator or state != "paid":
        booking["locator"] = locator
    planner.save(plan)


def trains_of(trip: dict, booking: dict) -> dict[str, Train | None]:
    return {d: planner.train_of(trip, d, key) for d, key in booking["trains"].items()}


IRYO_HOURS = 12


@dataclass
class Check:
    total_cents: int | None
    trains: dict[str, Train]
    problem: str | None = None
    warning: str | None = None


def _age(trains: dict[str, Train]) -> str | None:
    moments = [datetime.fromisoformat(t.fetched_at) for t in trains.values() if t and t.fetched_at]
    if not moments:
        return None
    oldest = min(moments)
    hours = int((datetime.now(timezone.utc) - oldest).total_seconds() // 3600)
    if hours < IRYO_HOURS:
        return None
    return f"{hours // 24} días" if hours >= 48 else f"{hours} horas"


def age(trip: dict, booking: dict) -> str | None:
    return _age(trains_of(trip, booking)) if booking["operator"] == "iryo" else None


def check(plan: dict, trip: dict, booking: dict) -> Check:
    trains = trains_of(trip, booking)
    results = planner.search_trips(plan, [(trip, list(booking["trains"]))], [booking["operator"]], live=True)[0]
    for direction, key in booking["trains"].items():
        result = results[direction][0]
        if result.status not in ("ok", "no_trains"):
            if booking["operator"] == "iryo" and trains[direction]:
                continue
            return Check(None, {}, f"no se ha podido comprobar el precio. {result.message or result.status}")
        trains[direction] = next((t for t in result.trains if t.key == key), None)
    if any(t is None or t.cheapest is None for t in trains.values()):
        return Check(None, {}, "el tren está completo o ya no existe")
    now = datetime.now(timezone.utc)
    if any(t.leaves <= now for t in trains.values()):
        return Check(None, {}, "ese tren ya ha salido")
    total = sum(t.cheapest.total_cents for t in trains.values())
    for direction, train in trains.items():
        if reason := planner.rejection(plan, trip, direction, train):
            return Check(total, trains, f"la {planner.DIRECTION_WORDS[direction]} {reason}")
        if planner.above_limit(plan, trip, direction, train):
            return Check(total, trains, f"la {planner.DIRECTION_WORDS[direction]} cuesta ahora "
                                        f"{euros(train.cheapest.total_cents)}, más que el máximo")
    old = _age(trains) if booking["operator"] == "iryo" else None
    warning = f"el precio de Iryo es de hace {old}" if old else None
    return Check(total, trains, warning=warning)


def accept(trip: dict, booking: dict, checked: Check) -> None:
    for direction, train in checked.trains.items():
        trip["trains"][direction] = [train.to_dict() if t["key"] == train.key else t for t in trip["trains"][direction]]
    booking["total_cents"] = checked.total_cents


def card_steps(plan: dict, operator: str) -> list[str]:
    steps = []
    abroad = operator == "renfe" and discounts.is_abroad(*planner.stations(plan))
    for n, code in enumerate(discounts.cards_of(plan)):
        card = discounts.CARDS.get(code or "")
        if not card or (abroad and code in discounts.FAMILY) or (code == "dorada" and operator != "renfe") or (code == "estudiante" and operator != "ouigo"):
            continue
        who = plan["people"][n] if n < len(plan["people"]) else f"la persona {n + 1}"
        steps.append(f"Escribe el número del carné de {who} ({card.label})." if operator == "ouigo"
                     else f"Añade el descuento de {who}: {card.label}.")
    return steps


def link(plan: dict, trip: dict, booking: dict, with_names: bool = True) -> tuple[str, list[str]]:
    origin, destination = planner.stations(plan)
    trains = trains_of(trip, booking)
    reverse = list(trains) == ["back"]
    if reverse:
        origin, destination = destination, origin
    day = parse_day(trip["back"] if reverse else trip["out"])
    back = parse_day(trip["back"]) if len(trains) == 2 else None
    first = trains["back" if reverse else "out"]
    operator = booking["operator"]
    cards = card_steps(plan, operator)
    if operator == "ouigo":
        people = store.people()
        names = [people.get(p, {}) for p in plan["people"]] if with_names else []
        names += [{}] * (plan["adults"] - len(names))
        travellers = [{**person, "card": card} for person, card in zip(names, discounts.cards_of(plan))]
        url = ouigo.link(origin, destination, day, back, travellers, first, trains.get("back") if back else None)
        return url, ["El enlace ya elige los trenes y la tarifa más barata.", *cards, "Revisa la página antes de pagar."]
    if operator == "iryo":
        return iryo.link(origin, destination, day, plan["adults"]), [*cards, "Comprueba el precio y elige el tren en la página."]
    url, steps = renfe.link(origin, destination, day, back)
    if plan["adults"] > 1:
        steps.append(f"Pon {plan['adults']} personas.")
    return url, [*steps, *cards, "Pulsa «Buscar billetes» y elige el tren."]
