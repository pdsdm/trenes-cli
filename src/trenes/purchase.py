from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from typing import Any, cast

from trenes.checkout import Leg, Order
from trenes.core import discounts, people
from trenes.core.extras import LABELS, Quote
from trenes.core.models import Fare, Train, euros, kids_text, known
from trenes.core.plans import Booking, Direction, Plan, Trip
from trenes.core.schedule import MADRID, parse_day
from trenes.operators import iryo, ouigo, renfe
from trenes.planning import planner
from trenes.storage import store

STATES = ("planned", "opened", "paid", "failed", "unknown")


def set_state(plan: Plan, booking: Booking, state: str, locator: str | None = None) -> None:
    booking["state"] = state
    booking["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if locator or state != "paid":
        booking["locator"] = locator
    planner.save(plan)


def trains_of(trip: Trip, booking: Booking) -> dict[Direction, Train | None]:
    return {d: planner.train_of(trip, d, key) for d, key in booking["trains"].items()}


IRYO_HOURS = 12


@dataclass
class Check:
    total_cents: int | None
    trains: dict[Direction, Train]
    problem: str | None = None
    warning: str | None = None


def _age(trains: Mapping[Direction, Train | None]) -> str | None:
    moments = [datetime.fromisoformat(t.fetched_at) for t in trains.values() if t and t.fetched_at]
    if not moments:
        return None
    oldest = min(moments)
    hours = int((datetime.now(timezone.utc) - oldest).total_seconds() // 3600)
    if hours < IRYO_HOURS:
        return None
    return f"{hours // 24} días" if hours >= 48 else f"{hours} horas"


def age(trip: Trip, booking: Booking) -> str | None:
    return _age(trains_of(trip, booking)) if booking["operator"] == "iryo" else None


def check(plan: Plan, trip: Trip, booking: Booking) -> Check:
    trains = trains_of(trip, booking)
    days: planner.Days = {"out": trip["out"], "back": trip["back"]}
    results = planner.search_trips(plan, [(days, list(booking["trains"]))], [booking["operator"]], live=True)[0]
    for direction, key in booking["trains"].items():
        result = results[direction][0]
        if result.status not in ("ok", "no_trains"):
            if booking["operator"] == "iryo" and trains[direction]:
                continue
            return Check(None, {}, f"no se ha podido comprobar el precio. {result.message or result.status}")
        trains[direction] = next((t for t in result.trains if t.key == key), None)
    ready = {d: t for d, t in trains.items() if t is not None}
    if len(ready) != len(trains) or any(t.cheapest is None for t in ready.values()):
        return Check(None, {}, "el tren está completo o ya no existe")
    now = datetime.now(timezone.utc)
    if any(t.leaves <= now for t in ready.values()):
        return Check(None, {}, "ese tren ya ha salido")
    total = sum(t.cents for t in ready.values())
    for direction, train in ready.items():
        if reason := planner.rejection(plan, trip, direction, train):
            return Check(total, ready, f"la {planner.DIRECTION_WORDS[direction]} {reason}")
        if planner.above_limit(plan, trip, direction, train):
            return Check(total, ready, f"la {planner.DIRECTION_WORDS[direction]} cuesta ahora "
                                      f"{euros(train.cents)}, más que el máximo")
    old = _age(ready) if booking["operator"] == "iryo" else None
    warning = f"el precio de Iryo es de hace {old}" if old else None
    return Check(total, ready, warning=warning)


def accept(trip: Trip, booking: Booking, checked: Check) -> None:
    for direction, train in checked.trains.items():
        trip["trains"][direction] = [train.to_dict() if t["key"] == train.key else t for t in trip["trains"][direction]]
    booking["total_cents"] = checked.total_cents
    booking.pop("choice", None)


def pick_fares(booking: Booking, chosen: dict[Direction, Quote]) -> None:
    booking["total_cents"] = sum(q.total_cents for q in chosen.values())
    booking["choice"] = {d: {
        "fare": q.fare.name, "family": q.fare.family, "total_cents": q.fare.total_cents,
        "extras": [{"name": p.offer.name, "covers": list(p.offer.covers), "units": p.units, "cents": p.cents,
                    "code": p.offer.code}
                   for p in q.picks]} for d, q in chosen.items()}


def _with_choice(train: Train | None, choice: dict[str, Any] | None) -> Train | None:
    if not train or not choice:
        return train
    return replace(train, fares=[Fare(choice["fare"], choice["total_cents"], choice["family"])])


def choice_steps(booking: Booking) -> list[str]:
    steps = []
    for direction, choice in booking.get("choice", {}).items():
        added = [f"{e['name']}{' ×' + str(e['units']) if e['units'] > 1 else ''} ({euros(e['cents'])})"
                 for e in choice["extras"] if e["cents"]]
        free = [_labels(e) for e in choice["extras"] if not e["cents"]]
        text = f"{planner.DIRECTION_WORDS[direction].capitalize()}: tarifa {choice['fare']}."
        if added:
            text += f" Añade: {', '.join(added)}."
        if free:
            text += f" Sin coste: {', '.join(free)}."
        steps.append(text)
    return steps


def _labels(extra: dict[str, Any]) -> str:
    return ", ".join(LABELS[code] for code in extra["covers"])


def card_steps(plan: Plan, operator: str) -> list[str]:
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


def kids_step(plan: Plan) -> list[str]:
    children, babies = plan.get("children", 0), plan.get("babies", 0)
    return [f"Añade {kids_text(children, babies)}."] if children or babies else []


def _iryo_cards(plan: Plan) -> bool:
    cards = {card for card in discounts.cards_of(plan) if card}
    return len(cards) <= 1 and cards <= set(iryo.CARD_CODES)


def can_guide(plan: Plan, trip: Trip, booking: Booking) -> bool:
    if has_assistance(plan):
        return False
    kids = plan.get("children", 0) + plan.get("babies", 0)
    if kids and (booking["operator"] not in ("ouigo", "iryo", "renfe") or len(plan.get("kid_people", [])) != kids):
        return False
    if not plan["people"] or len(plan["people"]) != plan["adults"]:
        return False
    if booking["operator"] == "ouigo":
        return True
    trains = cast(list[Train], list(trains_of(trip, booking).values()))
    if booking["operator"] == "iryo":
        return not any(t.changes for t in trains) and _iryo_cards(plan)
    return (booking["operator"] == "renfe"
            and all(t.leaves.date() >= renfe.FIRST_NEW_SHOP_DAY for t in trains))


def kids_of(plan: Plan, saved: dict[str, dict], trains: Mapping[Direction, Train]) -> list[dict]:
    day = min(t.leaves.astimezone(MADRID).date() for t in trains.values())
    kids = []
    for who in plan.get("kid_people", []):
        person = saved[who]
        kids.append({"name": person["name"], "surname": person["surname"], "group": people.group(person, day),
                     "birth": date.fromisoformat(person["birth"]).strftime("%d/%m/%Y"),
                     **{key: person[key] for key in ("document_type", "document") if person.get(key)}})
    return kids


def renfe_cards(plan: Plan) -> list[str | None]:
    abroad = discounts.is_abroad(*planner.stations(plan))
    return [None if card in discounts.FAMILY and abroad else card if card in discounts.FAMILY or card == "dorada"
            else None for card in discounts.cards_of(plan)]


def renfe_card(plan: Plan) -> str | None:
    return next((card for card in renfe_cards(plan) if card), None)


def order(plan: Plan, trip: Trip, booking: Booking, seat: str | None = None) -> Order:
    people = store.people()
    cards = discounts.cards_of(plan)
    trains = {d: t for d, t in trains_of(trip, booking).items() if t}
    hours = {d: (f"{t.leaves.astimezone(MADRID):%H:%M}", f"{t.arrives.astimezone(MADRID):%H:%M}")
             for d, t in trains.items()}
    choice = booking.get("choice", {})
    legs: dict[str, Leg] = {d: Leg(t.service, t.leaves.date(), *hours[d], choice[d]["fare"] if d in choice else known(t.cheapest).name)
            for d, t in trains.items()}
    return Order([people[p] for p in plan["people"]], booking["total_cents"], [h for pair in hours.values() for h in pair],
                 {d: c["extras"] for d, c in choice.items()},
                 any((card := discounts.CARDS.get(c or "")) and card.ouigo for c in cards), legs, seat,
                 renfe_card(plan) if booking["operator"] == "renfe" else None,
                 renfe_cards(plan) if booking["operator"] == "renfe"
                 else [c if c in iryo.CARD_CODES else None for c in cards] if booking["operator"] == "iryo" else [],
                 kids_of(plan, people, trains) if booking["operator"] in ("ouigo", "iryo", "renfe") else [])


ATENDO_STEP = ("Asistencia en estación (Renfe Atendo): pídela en la web de Renfe "
               "(https://www.renfe.com/es/gl/viaxar/informacion-util/servicio-de-asistencia/que-es), "
               "por teléfono en el 91 320 320 (Renfe) o en el 91 774 40 40 (Adif Acerca), o en la oficina de la estación. "
               "Hasta 30 minutos antes de la salida si la estación tiene servicio permanente, y hasta 12 horas antes si el servicio es puntual.")


def assisted_people(plan: Plan) -> list[dict]:
    saved = store.people()
    return [saved[p] for p in [*plan["people"], *plan.get("kid_people", [])] if p in saved]


def has_assistance(plan: Plan) -> bool:
    return any(people.assistance(person) for person in assisted_people(plan))


def assistance_steps(plan: Plan, operator: str) -> list[str]:
    found = assisted_people(plan)
    steps = []
    if any(p.get("mobility") == "si" for p in found):
        steps.append("Movilidad reducida: marca tú esa necesidad en la web. La CLI no rellena ese campo.")
    if any(p.get("companion") == "si" for p in found):
        steps.append("Acompañante: revisa en la web si pide datos o billete del acompañante. La CLI no lo rellena.")
    if any(p.get("atendo") == "si" for p in found):
        steps.append(ATENDO_STEP if operator == "renfe" else
                     f"Asistencia en estación: Atendo es el servicio de Renfe. Pide la de {operator} en su web.")
    return steps


def link(plan: Plan, trip: Trip, booking: Booking, with_names: bool = True) -> tuple[str, list[str]]:
    url, steps = route(plan, trip, booking, with_names)
    return url, [*assistance_steps(plan, booking["operator"]), *steps]


def route(plan: Plan, trip: Trip, booking: Booking, with_names: bool = True) -> tuple[str, list[str]]:
    origin, destination = planner.stations(plan)
    choice = booking.get("choice", {})
    trains = {d: _with_choice(t, choice.get(d)) for d, t in trains_of(trip, booking).items()}
    extra = choice_steps(booking)
    reverse = list(trains) == ["back"]
    if reverse:
        origin, destination = destination, origin
    day = parse_day(known(trip["back"]) if reverse else trip["out"])
    back = parse_day(known(trip["back"])) if len(trains) == 2 else None
    first = trains["back" if reverse else "out"]
    operator = booking["operator"]
    cards = card_steps(plan, operator)
    if operator == "ouigo":
        people = store.people()
        names = [people.get(p, {}) for p in plan["people"]] if with_names else []
        names += [{}] * (plan["adults"] - len(names))
        travellers = [{**person, "card": card} for person, card in zip(names, discounts.cards_of(plan))]
        url = ouigo.link(origin, destination, day, back, travellers, first, trains.get("back") if back else None,
                         plan.get("children", 0), plan.get("babies", 0))
        return url, ["El enlace ya elige los trenes y la tarifa.", *extra, *cards, *kids_step(plan),
                     "Revisa la página antes de pagar."]
    if operator == "iryo":
        return iryo.link(origin, destination, day, plan["adults"], back, discounts.cards_of(plan),
                         plan.get("children", 0), plan.get("babies", 0)), [
            *cards, "Comprueba el precio y elige el tren en la página.", *extra]
    url, steps = renfe.link(origin, destination, day, back)
    if plan["adults"] > 1:
        steps.append(f"Pon {plan['adults']} personas.")
    return url, [*steps, *cards, *kids_step(plan), "Pulsa «Buscar billetes» y elige el tren.", *extra]
