import math
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path

from trenes.core import discounts
from trenes.core.models import euros, known
from trenes.core.plans import (
    Booking,
    Direction,
    Plan,
    Saving,
    Trip,
    WatchSettings,
    check_status,
    kids_of,
    with_kids,
)
from trenes.core.schedule import day_text, today
from trenes.planning import advice, flexible, planner
from trenes.storage import history, store

ANSWERED = ("ok", "no_trains")
NOT_ASKED = ("not_checked", "not_served")
GOALS = ("target_cents", "saving", "lows", "flexible")


@dataclass(frozen=True)
class Event:
    kind: str
    trip: int
    before_cents: int | None
    after_cents: int | None
    text: str
    locked_cents: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


def _status(trip: Trip, direction: Direction, operator: str) -> str:
    return check_status(trip, direction, operator)


def _comparable(plan: Plan, before: Trip, after: Trip) -> bool:
    for direction in planner.free_directions(after):
        for operator in plan["operators"]:
            pair = {_status(before, direction, operator), _status(after, direction, operator)}
            if not pair <= {*ANSWERED, *NOT_ASKED} or "ok" in pair and pair & {*NOT_ASKED}:
                return False
    return True


def _cents(bookings: list[Booking]) -> int | None:
    return sum(b["total_cents"] for b in bookings) if bookings else None


def _price(trip: Trip, bookings: list[Booking]) -> str:
    return euros(_cents(bookings), any(planner.is_estimated(trip, b) for b in bookings))


def _sold_out(before: Trip, after: Trip) -> list[str]:
    texts = []
    for booking in planner.pending_bookings(before):
        for direction, key in booking["trains"].items():
            if _status(after, direction, booking["operator"]) not in ANSWERED:
                continue
            old, new = planner.train_of(before, direction, key), planner.train_of(after, direction, key)
            if old and not (new and new.cheapest):
                problem = "está completo" if new else "ya no está a la venta"
                texts.append(f"el {old.operator.capitalize()} de las {old.leaves:%H:%M} "
                             f"({planner.DIRECTION_WORDS[direction]}) {problem}")
    return texts


def _departed(trip: Trip, now: datetime) -> bool:
    trains = [planner.train_of(trip, d, key) for b in planner.pending_bookings(trip) for d, key in b["trains"].items()]
    return any(t and t.leaves <= now for t in trains)


def _moved(old: Trip, new: Trip) -> str:
    was, now = _trains(old, planner.pending_bookings(old)), _trains(new, planner.pending_bookings(new))
    return f" Cambia el tren: antes {was}; ahora {now}." if was and was != now else ""


def compare(before: Plan, after: Plan, threshold_cents: int = 100, now: datetime | None = None) -> list[Event]:
    events = []
    same_party = discounts.cards_of(before) == discounts.cards_of(after)
    old_trips = {t["n"]: t for t in before["trips"]}
    for new in after["trips"]:
        old = old_trips.get(new["n"])
        if not old or (old["out"], old["back"]) != (new["out"], new["back"]):
            continue
        free = planner.free_directions(new)
        if old["skip"] or new["skip"] or not free or free != planner.free_directions(old) or now and _departed(old, now):
            continue
        comparable = _comparable(after, old, new)
        pending = planner.pending_bookings(new)
        was, total = _cents(planner.pending_bookings(old)), _cents(pending) if comparable else None
        bought = planner.locked_bookings(new)
        locked = _cents(bought) or 0
        word = planner.DIRECTION_WORDS[free[0]] if bought else ""
        leg, whose = (f" para la {word}", f"la {word} ") if bought else ("", "")
        before_text = _price(old, planner.pending_bookings(old))
        head = f"Viaje {new['n']} ({day_text(date.fromisoformat(new['out']))}): "
        events += [Event("sold_out", new["n"], was, total, head + text, locked) for text in _sold_out(old, new)]
        if not comparable or not same_party or was == total:
            continue
        if was is None:
            events.append(Event("found", new["n"], was, total, f"{head}ya hay trenes{leg}, por {_price(new, pending)}",
                                locked))
        elif total is None:
            events.append(Event("lost", new["n"], was, total,
                                f"{head}ya no hay trenes{leg} que cumplan el plan (antes {before_text})", locked))
        elif abs(total - was) >= threshold_cents:
            kind, verb = ("fell", "baja") if total < was else ("rose", "sube")
            text = f"{head}{whose}{verb} de {before_text} a {_price(new, pending)}"
            if bought:
                saving = f" Ahorras {euros(was - total)}." if total < was else ""
                text += (f".{saving} Total del viaje: {_price(new, new['bookings'])}, "
                         f"con {_price(new, bought)} ya comprometidos")
            if moved := _moved(old, new):
                text += f".{moved.removesuffix('.')}"
            events.append(Event(kind, new["n"], was, total, text, locked))
    return events


def _trains(trip: Trip, bookings: list[Booking]) -> str:
    legs = {d: train for b in bookings for d, key in b["trains"].items() if (train := planner.train_of(trip, d, key))}
    return ", ".join(f"{planner.DIRECTION_WORDS[d]} {legs[d].operator.capitalize()} {legs[d].leaves:%H:%M}"
                     for d in planner.DIRECTIONS if d in legs)


def _sure(trip: Trip) -> bool:
    return planner.is_complete(trip) and all(
        _status(trip, d, b["operator"]) == "ok" for b in planner.pending_bookings(trip) for d in b["trains"])


def needed(saving: Saving, cents: int) -> int:
    return saving["cents"] if "cents" in saving else math.ceil(cents * saving["percent"] / 100)


def starting_prices(before: Plan, after: Plan, base: dict[str, dict]) -> dict[str, dict]:
    found, old_trips = {}, {t["n"]: t for t in before["trips"]}
    same_party = discounts.cards_of(before) == discounts.cards_of(after)

    def about(trip: Trip) -> dict:
        return {"out": trip["out"], "back": trip["back"], "legs": list(planner.free_directions(trip)),
                "cards": list(discounts.cards_of(after))}

    for new in after["trips"]:
        number, facts = str(new["n"]), about(new)
        if number in base and {k: base[number][k] for k in facts} == facts:
            found[number] = base[number]
            continue
        old = old_trips.get(new["n"])
        sources = [old] if old and same_party and about(old) == facts else []
        source = next((t for t in [*sources, new] if not t["skip"] and facts["legs"] and _sure(t)), None)
        if source:
            found[number] = {**facts, "cents": _cents(planner.pending_bookings(source))}
    return found


def reached(before: Plan, after: Plan, settings: WatchSettings,
            now: datetime | None = None) -> tuple[list[Event], dict[str, dict]]:
    events, kept = [], {}
    target_cents, saving_goal = settings.get("target_cents") or 0, settings.get("saving")
    alerted, base = settings.get("alerted", {}), settings.get("base", {})
    old_trips = {t["n"]: t for t in before["trips"]}
    for new in after["trips"]:
        number, free = str(new["n"]), planner.free_directions(new)
        pending = planner.pending_bookings(new)
        if new["skip"] or not free or now and _departed(new, now):
            continue
        about = {"out": new["out"], "back": new["back"], "legs": free}
        last = alerted.get(number)
        if last and any(last[k] != v for k, v in about.items()):
            last = None
        sure, total = _sure(new), _cents(pending) or 0
        start = base[number]["cents"] if saving_goal and number in base else None
        saving_limit = start - needed(saving_goal, start) if saving_goal and start is not None else 0
        if sure and total > max(target_cents, saving_limit):
            if last and any(_status(new, d, o) not in ANSWERED for d, o in last["operators"]):
                kept[number] = last
            continue
        if not sure or last and total >= last["cents"]:
            if last:
                kept[number] = last
            continue
        kept[number] = {**about, "cents": total, "operators": [[d, b["operator"]] for b in pending for d in b["trains"]]}
        old = old_trips.get(new["n"])
        same = (old and (old["out"], old["back"]) == (new["out"], new["back"]) and planner.free_directions(old) == free
                and discounts.cards_of(before) == discounts.cards_of(after))
        earlier = old if same else None
        was = _cents(planner.pending_bookings(earlier)) if earlier and planner.is_complete(earlier) else None
        drop = was - total if was is not None else 0
        locked = planner.locked_bookings(new)
        leg = f"la {planner.DIRECTION_WORDS[free[0]]} " if locked else ""
        price = _price(new, pending)
        change = (f"baja de {_price(earlier, planner.pending_bookings(earlier))} a {price}" if earlier and drop > 0
                  else f"cuesta {price}")
        saving = (f" Ahorras {euros(start - total)} respecto a los {euros(start)} iniciales."
                  if start is not None and total <= saving_limit else
                  f" Ahorras {euros(drop)}." if drop > 0 else "")
        goal = f" Objetivo: {euros(target_cents)}." if total <= target_cents else ""
        events.append(Event("target" if goal else "saving", new["n"], was, total,
                            f"Viaje {new['n']} ({day_text(date.fromisoformat(new['out']))}): {leg}{change}."
                            f"{goal}{saving} Trenes: {_trains(new, pending)}."
                            f"{_moved(earlier, new) if earlier else ''} "
                            f"Revisa con `trenes ver {after['name']}`.", _cents(locked) or 0))
    return events, kept


def check(before: Plan, after: Plan, now: datetime | None = None) -> list[Event]:
    events, settings = compare(before, after, now=now), after.get("watch", {})
    if not settings.get("target_cents") and not settings.get("saving"):
        return events
    if settings.get("saving"):
        settings["base"] = starting_prices(before, after, settings.get("base", {}))
    hits, settings["alerted"] = reached(before, after, settings, now)
    done = {e.trip for e in hits}
    return hits + [e for e in events if e.kind in ("sold_out", "lost") or e.kind == "found" and e.trip not in done]


def lows(plan: Plan, now: datetime | None = None) -> list[Event]:
    events, known = [], {}
    for trip in plan["trips"]:
        if trip["skip"] or not planner.free_directions(trip) or now and _departed(trip, now):
            continue
        legs = {d: (b["operator"], key) for b in planner.pending_bookings(trip) for d, key in b["trains"].items()}
        for direction, (operator, key) in legs.items():
            train = planner.train_of(trip, direction, key)
            if not train or not train.cheapest or _status(trip, direction, operator) != "ok":
                continue
            place = direction, operator
            if place not in known:
                known[place] = history.seen(*history.route_of(plan, direction), operator, plan["adults"],
                                        with_kids(plan.get("cards"), *kids_of(plan)))
            rows = [r for r in known[place] if r.estimated == train.estimated]
            if not advice.enough(rows) or train.cheapest.total_cents >= (lowest := min(r.cents for r in rows)):
                continue
            total = train.cheapest.total_cents
            events.append(Event("low", trip["n"], lowest, total,
                                f"Viaje {trip['n']} ({day_text(date.fromisoformat(trip['out']))}): "
                                f"{planner.DIRECTION_WORDS[direction]} {operator.capitalize()} {train.leaves:%H:%M} por "
                                f"{euros(total, train.estimated)}, el precio más bajo que has guardado para esta ruta y este "
                                f"operador. El mínimo anterior era {euros(lowest, train.estimated)}. "
                                f"Revisa con `trenes aconsejar {plan['name']} --viaje {trip['n']}`."))
    return events


def other_dates(explored: list[flexible.TripOptions], failed: bool, saving: Saving | None,
                offered: dict[str, dict]) -> tuple[list[tuple[flexible.TripOptions, flexible.Option]], dict[str, dict]]:
    found, kept = [], {}
    for item in explored:
        trip, number, free = item.trip, str(item.trip["n"]), list(planner.free_directions(item.trip))
        if not free:
            continue
        about = {"out": trip["out"], "back": trip["back"], "legs": free}
        last = offered.get(number)
        if last and any(last[k] != v for k, v in about.items()):
            last = None
        answered = all(_status(trip, d, o) in (*ANSWERED, *NOT_ASKED) for d in free for o in trip["checks"][d])
        if not item.current or not _sure(trip) or not answered:
            if last:
                kept[number] = last
            continue
        least = needed(saving, item.current.total_cents) if saving else 0
        good = [o for o in item.by_days() if o.moved and item.is_worth_it(o) and (item.saving(o) or 0) >= least]
        best = min(good, key=lambda o: (o.total_cents, o.score), default=None)
        if best and (not last or best.total_cents < last["cents"]):
            found.append((item, best))
            kept[number] = {**about, "cents": best.total_cents}
        elif last and (best or failed):
            kept[number] = last
    return found, kept


def status_path(plan_name: str) -> Path:
    return store.home() / "watch" / f"{store.check_name(plan_name)}.json"


def status(plan_name: str) -> dict:
    return store.read_json(status_path(plan_name), {})


def save_status(plan_name: str, **values: object) -> None:
    store.write_json(status_path(plan_name), {**status(plan_name), **values})


def failed_operators(plan: Plan) -> list[str]:
    first = today().isoformat()
    return [o for o in plan["operators"] if any(
        _status(t, d, o) not in (*ANSWERED, *NOT_ASKED)
        for t in plan["trips"] if not t["skip"] for d in planner.free_directions(t) if known(t[d]) >= first)]
