from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from . import cache, copies, discounts, quota, schedule, store
from .errors import UsageError
from .models import OPERATORS, SearchResult, Train, euros
from .operators import iryo, ouigo, renfe
from .schedule import MADRID, Rule, Window, parse_day, parse_time
from .stations import Station, iryo_serves, normalise, resolve

PREFERENCES = ("best", "price", "fastest", "earliest", "latest")
PREFERENCE_WORDS = {"mejor": "best", "precio": "price", "rapido": "fastest", "primero": "earliest", "ultimo": "latest"}
DIRECTIONS = ("out", "back")
IRYO_TABS = 4
CENTS_PER_HOUR = 1200
CENTS_PER_CHANGE = 1000
CENTS_PER_BOOKING = 300
DIRECTION_WORDS = {"out": "ida", "back": "vuelta"}
STATUS_WORDS = {"not_checked": "sin consultar", "blocked": "consulta rechazada", "upstream_unavailable": "no responde",
                "api_changed": "formato cambiado"}
VALID_STATUS = ("ok", "no_trains", "not_served", "not_checked")
ANSWERED = ("ok", "no_trains", "not_served")
LOCKED = ("opened", "paid", "unknown")


@dataclass
class Request:
    origin: Station
    destination: Station
    day: date
    back: date | None
    out_window: Window
    back_window: Window
    cards: list[str | None]

    @property
    def adults(self) -> int:
        return len(self.cards)


def search(requests: list[Request], operators: list[str], progress=lambda text: None, fresh: bool = True,
           stats: cache.Stats | None = None, stop_when_blocked: bool = False, live: bool = False) -> list[dict]:
    session = cache.Session(fresh, stats)
    found = [{"out": [], "back": []} for _ in requests]
    refused: set[str] = set()

    def is_stopped(operator: str, index: int, directions: tuple[str, ...]) -> bool:
        if operator not in refused:
            return False
        for direction in directions:
            day = requests[index].day if direction == "out" else requests[index].back
            if day:
                found[index][direction].append(SearchResult(
                    operator, day, "not_checked", message="No se ha consultado porque el operador rechazó otra consulta."))
        return True

    def note_refusal(result: SearchResult) -> None:
        if stop_when_blocked and result.status == "blocked":
            refused.add(result.operator)

    def renfe_one(client, index: int, direction: str) -> None:
        if is_stopped("renfe", index, (direction,)):
            return
        r = requests[index]
        pair = (r.origin, r.destination, r.day, r.out_window) if direction == "out" else (
            r.destination, r.origin, r.back, r.back_window)
        key = ["renfe", pair[0].code, pair[1].code, pair[2].isoformat(), str(pair[3]), r.adults]
        result = session.get(key, lambda: [renfe.search(client, pair[0], pair[1], pair[2], r.adults, pair[3])])[0]
        note_refusal(result)
        for train in result.trains:
            discounts.estimate(train, r.cards, discounts.is_abroad(pair[0], pair[1]))
        found[index][direction].append(result)
        progress(f"Renfe {pair[2]}")

    def renfe_all() -> None:
        client = renfe.Client()
        try:
            jobs = [(i, d) for i, r in enumerate(requests) for d in DIRECTIONS if d == "out" or r.back]
            with ThreadPoolExecutor(2) as pool:
                list(pool.map(lambda job: renfe_one(client, *job), jobs))
        finally:
            client.close()

    def ouigo_all() -> None:
        with ouigo.browser() as browser:
            for index, r in enumerate(requests):
                if is_stopped("ouigo", index, DIRECTIONS):
                    continue
                key = ["ouigo", r.origin.code, r.destination.code, r.day.isoformat(),
                       r.back.isoformat() if r.back else None, r.cards]
                results = session.get(key, lambda: ouigo.search(browser, r.origin, r.destination, r.day, r.back, r.cards))
                for direction, window, result in zip(DIRECTIONS, (r.out_window, r.back_window), results):
                    note_refusal(result)
                    result.trains = [t for t in result.trains if window.contains(t.leaves)]
                    if result.status == "ok" and not result.trains:
                        result.status = "no_trains"
                    found[index][direction].append(result)
                progress(f"Ouigo {r.day}")

    def iryo_ask(browser, origin: Station, destination: Station, day: date, adults: int) -> SearchResult:
        if iryo_serves(origin, destination):
            if not quota.use(force=live):
                free = quota.free_at() or cache.now()
                return SearchResult("iryo", day, "not_checked",
                                    message=f"Iryo limita las consultas. Repite el comando a partir de las "
                                            f"{free.astimezone(MADRID) + timedelta(minutes=1):%H:%M}.")
        result = iryo.search(browser, origin, destination, day, adults)
        if result.status == "blocked":
            quota.block()
        return result

    def iryo_one(browser, index: int, direction: str) -> None:
        r = requests[index]
        pair, day, window = ((r.origin, r.destination), r.day, r.out_window) if direction == "out" else (
            (r.destination, r.origin), r.back, r.back_window)
        key = iryo_key(index, direction)
        copy = None if live else copies.find(*pair, day, window, r.cards)
        if copy and (not fresh or cache.now() - datetime.fromisoformat(copy.fetched_at) < cache.VALID_FOR):
            result = copy
        else:
            result = session.get(key, lambda: [iryo_ask(browser, *pair, day, r.adults)])[0]
            if result.status not in ANSWERED and not live:
                saved = copy or next(iter(cache.read(key) or []), None)
                if saved:
                    saved.message = result.message
                    result = saved
        if result is not copy:
            result.trains = [t for t in result.trains if window.contains(t.leaves)]
            for train in result.trains:
                discounts.estimate(train, r.cards, discounts.is_abroad(*pair))
            if result.status == "ok" and not result.trains:
                result.status = "no_trains"
        found[index][direction].append(result)
        progress(f"Iryo {day}")

    def iryo_key(index: int, direction: str) -> list:
        r = requests[index]
        a, b, day = (r.origin, r.destination, r.day) if direction == "out" else (r.destination, r.origin, r.back)
        return ["iryo", a.code, b.code, day.isoformat(), r.adults]

    def iryo_age(job: tuple[int, str]) -> str:
        saved = cache.read(iryo_key(*job))
        return saved[0].fetched_at if saved else ""

    def iryo_all() -> None:
        jobs = [(i, d) for i, r in enumerate(requests) for d in DIRECTIONS if d == "out" or r.back]
        with iryo.browser() as browser:
            with ThreadPoolExecutor(IRYO_TABS) as pool:
                list(pool.map(lambda job: iryo_one(browser, *job), sorted(jobs, key=iryo_age)))

    with ThreadPoolExecutor(3) as pool:
        jobs = [pool.submit(f) for name, f in (("renfe", renfe_all), ("ouigo", ouigo_all), ("iryo", iryo_all))
                if name in operators]
        for job in jobs:
            job.result()
    for results in found:
        for direction in DIRECTIONS:
            results[direction].sort(key=lambda x: OPERATORS.index(x.operator))
    return found


def iryo_missing(trip: dict, direction: str) -> bool:
    return trip["checks"][direction].get("iryo", {}).get("status", "not_served") not in ANSWERED


def stations(plan: dict) -> tuple[Station, Station]:
    return resolve(plan["origin"]), resolve(plan["destination"])


def cards_of(plan: dict) -> list[str | None]:
    return plan.get("cards") or [None] * plan["adults"]


def saved_cards(plan: dict) -> list[str | None]:
    if not plan["people"]:
        return cards_of(plan)
    people = store.people()
    missing = [p for p in plan["people"] if p not in people]
    if missing:
        raise UsageError(f"El plan usa a {', '.join(missing)}, que ya no está en `trenes personas lista`.")
    return [people[p].get("card") for p in plan["people"]]


def update_cards(plan: dict) -> None:
    cards = saved_cards(plan)
    if cards == cards_of(plan):
        return
    plan["cards"] = cards
    for trip in plan["trips"]:
        for direction in free_directions(trip):
            if any(t["operator"] == "iryo" for t in trip["trains"][direction]):
                trip["trains"][direction] = [t for t in trip["trains"][direction] if t["operator"] != "iryo"]
                trip["checks"][direction]["iryo"] = {"status": "not_checked", "message": None}


def request_for(plan: dict, trip: dict, wanted: list[str] | None = None) -> Request:
    origin, destination = stations(plan)
    if wanted == ["back"]:
        return Request(destination, origin, parse_day(trip["back"]), None, Rule.parse(plan["back"]).window, Window(),
                       cards_of(plan))
    if wanted == ["out"]:
        return Request(origin, destination, parse_day(trip["out"]), None, Rule.parse(plan["out"]).window, Window(),
                       cards_of(plan))
    return Request(origin, destination, parse_day(trip["out"]), parse_day(trip["back"]) if trip["back"] else None,
                   Rule.parse(plan["out"]).window, Rule.parse(plan["back"]).window if plan["back"] else Window(),
                   cards_of(plan))


def new_plan(name: str, origin: Station, destination: Station, out: Rule, back: Rule | None,
             days: list[tuple[date, date | None]], people: list[str], cards: list[str | None], max_price: float | None,
             prefer: str, operators: list[str], direct: bool = False) -> dict:
    prefer = PREFERENCE_WORDS.get(normalise(prefer), prefer)
    if prefer not in PREFERENCES:
        raise UsageError(f"{prefer!r} no es una preferencia. Usa {', '.join(PREFERENCE_WORDS)}.")
    return {
        "version": 1, "name": name, "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "origin": origin.code, "destination": destination.code, "out": str(out), "back": str(back) if back else None,
        "people": people, "adults": len(cards), "cards": cards, "max_price_cents": round(max_price * 100) if max_price else None,
        "prefer": prefer, "operators": operators, "direct": direct,
        "trips": [{"n": n, "out": a.isoformat(), "back": b.isoformat() if b else None, "skip": False, "pins": {},
                   "trains": {"out": [], "back": []}, "checks": {"out": {}, "back": {}}, "bookings": []}
                  for n, (a, b) in enumerate(days, 1)],
    }


def search_trips(plan: dict, jobs: list[tuple[dict, list[str]]], operators: list[str],
                 progress=lambda text: None, fresh: bool = True, stats: cache.Stats | None = None,
                 live: bool = False) -> list[dict]:
    options = {"live": True} if live else {}
    found = search([request_for(plan, trip, wanted) for trip, wanted in jobs], operators, progress, fresh, stats,
                   **options)
    return [{"out": [], "back": results["out"]} if wanted == ["back"] else results
            for (_, wanted), results in zip(jobs, found)]


def apply_results(plan: dict, trip: dict, results: dict) -> None:
    for direction in free_directions(trip):
        for result in results[direction]:
            old = [t for t in trip["trains"][direction] if t["operator"] == result.operator]
            if result.operator == "iryo" and old and result.status == "not_checked":
                continue
            if old and result.status not in VALID_STATUS:
                trip["checks"][direction][result.operator] = {"status": result.status, "message": result.message}
                continue
            trip["trains"][direction] = [t for t in trip["trains"][direction] if t["operator"] != result.operator]
            trip["trains"][direction] += [t.to_dict() for t in result.trains]
            trip["checks"][direction][result.operator] = {"status": result.status, "message": result.message}
    choose(plan, trip)


def needs_iryo(trip: dict) -> bool:
    today, oldest = schedule.today().isoformat(), cache.now() - cache.IRYO_VALID_FOR
    return not trip["skip"] and any(
        iryo_missing(trip, d) or any(t["operator"] == "iryo" and t.get("fetched_at")
                                     and datetime.fromisoformat(t["fetched_at"]) <= oldest for t in trip["trains"][d])
        for d in free_directions(trip) if trip[d] >= today)


def refresh(plan: dict, trips: list[dict], progress=lambda text: None, fresh: bool = True,
            stats: cache.Stats | None = None, operators: list[str] | None = None) -> None:
    update_cards(plan)
    now = schedule.today().isoformat()
    jobs = [(t, [d for d in free_directions(t) if t[d] >= now]) for t in trips]
    jobs = [(t, wanted) for t, wanted in jobs if wanted]
    for (trip, _), results in zip(jobs, search_trips(plan, jobs, operators or plan["operators"], progress, fresh, stats)):
        apply_results(plan, trip, results)


def is_locked(trip: dict) -> bool:
    return any(b["state"] in LOCKED for b in trip["bookings"])


def directions(trip: dict) -> list[str]:
    return ["out", "back"] if trip["back"] else ["out"]


def free_directions(trip: dict) -> list[str]:
    locked = {d for b in trip["bookings"] if b["state"] in LOCKED for d in b["trains"]}
    return [d for d in directions(trip) if d not in locked]


def locked_bookings(trip: dict) -> list[dict]:
    return [b for b in trip["bookings"] if b["state"] in LOCKED]


def pending_bookings(trip: dict) -> list[dict]:
    return [b for b in trip["bookings"] if b["state"] not in LOCKED]


def connects(trip: dict, direction: str, train: Train) -> bool:
    for booking in locked_bookings(trip):
        for other, key in booking["trains"].items():
            bought = train_of(trip, other, key)
            if bought and not (train.arrives < bought.leaves if direction == "out" else train.leaves > bought.arrives):
                return False
    return True


def is_complete(trip: dict) -> bool:
    return {d for b in trip["bookings"] for d in b["trains"]} == set(directions(trip))


def _latest(plan: dict, trip: dict, direction: str) -> datetime:
    return datetime.combine(parse_day(trip[direction]), parse_time(plan["arrive_by"]), MADRID)


def rejection(plan: dict, trip: dict, direction: str, train: Train) -> str | None:
    if plan.get("arrive_by") and train.arrives > (latest := _latest(plan, trip, direction)):
        arrives = train.arrives.astimezone(MADRID)
        if arrives.date() == latest.date():
            return f"llega a las {arrives:%H:%M} y el límite es {latest:%H:%M}"
        return (f"llega el {schedule.day_text(arrives.date())} a las {arrives:%H:%M} y el límite es "
                f"{schedule.day_text(latest.date())} a las {latest:%H:%M}")
    if plan.get("direct") and train.changes:
        return "tiene transbordo y el plan es solo de trenes directos"
    return None


def candidates(plan: dict, trip: dict, direction: str) -> list[Train]:
    trains = [Train.from_dict(t) for t in trip["trains"][direction]]
    trains = [t for t in trains if t.cheapest and t.operator in plan["operators"] and not rejection(plan, trip, direction, t)]
    if pin := trip["pins"].get(direction):
        return [t for t in trains if t.key == pin and not above_limit(plan, trip, direction, t)]
    return [t for t in trains if not above_limit(plan, {}, direction, t)]


def _score(prefer: str, trains: tuple[Train, ...], adults: int, bookings: int = 1) -> tuple:
    total = sum(t.cheapest.total_cents for t in trains)
    minutes = sum(t.minutes for t in trains)
    clock = sum(t.leaves.hour * 60 + t.leaves.minute for t in trains)
    comfort = minutes * CENTS_PER_HOUR // 60 + sum(t.changes for t in trains) * CENTS_PER_CHANGE
    order = {"best": (total + comfort * adults + bookings * CENTS_PER_BOOKING, total),
             "price": (total, bookings, minutes), "fastest": (minutes, total, bookings),
             "earliest": (clock, total, bookings), "latest": (-clock, total, bookings)}
    return (*order[prefer], tuple(t.key for t in trains))


def one_booking(trip: dict, operator: str) -> bool:
    return operator == "ouigo" or operator == "renfe" and renfe.same_shop(parse_day(trip["out"]), parse_day(trip["back"]))


def payments(trip: dict, trains: tuple[Train, ...]) -> int:
    together = len(trains) == 2 and trains[0].operator == trains[1].operator and one_booking(trip, trains[0].operator)
    return 1 if together else len(trains)


def _best_by_operator(plan: dict, trains: list[Train]) -> list[Train]:
    best: dict[str, tuple[tuple, Train]] = {}
    for train in trains:
        score = _score(plan["prefer"], (train,), plan["adults"])
        if train.operator not in best or score < best[train.operator][0]:
            best[train.operator] = score, train
    return [train for _, train in best.values()]


def choose(plan: dict, trip: dict) -> None:
    free = free_directions(trip)
    if not free:
        return
    locked = locked_bookings(trip)
    out = candidates(plan, trip, "out") if "out" in free else []
    back = candidates(plan, trip, "back") if "back" in free else []
    if locked:
        options = [(t,) for d, trains in (("out", out), ("back", back)) for t in trains if connects(trip, d, t)]
    elif not trip["back"]:
        options = [(a,) for a in out]
    elif out and back and max(t.arrives for t in out) < min(t.leaves for t in back):
        options = [(a, b) for a in _best_by_operator(plan, out) for b in _best_by_operator(plan, back)]
    else:
        options = [(a, b) for a in out for b in back if b.leaves > a.arrives]
    trip["bookings"] = locked
    if not options:
        return
    best = min(options, key=lambda o: _score(plan["prefer"], o, plan["adults"], payments(trip, o)))
    groups: list[list[tuple[str, Train]]] = []
    for direction, train in zip(free, best):
        if groups and groups[-1][0][1].operator == train.operator and one_booking(trip, train.operator):
            groups[-1].append((direction, train))
        else:
            groups.append([(direction, train)])
    trip["bookings"] = locked + [{
        "operator": group[0][1].operator, "trains": {d: t.key for d, t in group},
        "total_cents": sum(t.cheapest.total_cents for _, t in group), "state": "planned", "locator": None,
        "updated": None,
    } for group in groups]


def unchecked(plan: dict, trip: dict, direction: str) -> str | None:
    names = [o.capitalize() for o in plan["operators"]
             if trip["checks"][direction].get(o, {}).get("status") == "not_checked"]
    return f"{' y '.join(names)} sin consultar" if names else None


def problem(plan: dict, trip: dict, direction: str) -> str | None:
    if candidates(plan, trip, direction):
        return None
    if direction in trip["pins"]:
        train = train_of(trip, direction, trip["pins"][direction])
        if not train or not train.cheapest or train.operator not in plan["operators"]:
            return "tu tren elegido no está disponible"
        reason = rejection(plan, trip, direction, train)
        return f"tu tren elegido {reason or f'cuesta {euros(train.cheapest.total_cents)} y supera el máximo'}"
    trains = [Train.from_dict(t) for t in trip["trains"][direction]]
    if not trains:
        failed = any(c["status"] not in ("ok", "no_trains", "not_served", "not_checked")
                     for c in trip["checks"][direction].values())
        return "búsqueda fallida" if failed else unchecked(plan, trip, direction) or "sin trenes en la franja"
    priced = [t for t in trains if t.cheapest and not (plan.get("direct") and t.changes)]
    if plan.get("arrive_by") and priced:
        latest = _latest(plan, trip, direction)
        priced = [t for t in priced if t.arrives <= latest]
        if not priced:
            return f"todos llegan después de las {plan['arrive_by']}"
    if not priced:
        return "sin trenes directos" if any(t.cheapest for t in trains) else "todo completo"
    return f"desde {euros(min(t.cheapest.total_cents for t in priced))}"


def best_single(plan: dict, trip: dict, direction: str) -> Train | None:
    return min(candidates(plan, trip, direction), key=lambda t: _score(plan["prefer"], (t,), plan["adults"]),
               default=None)


def train_of(trip: dict, direction: str, key: str) -> Train | None:
    return next((Train.from_dict(t) for t in trip["trains"][direction] if t["key"] == key), None)


def total(trip: dict) -> int | None:
    return sum(b["total_cents"] for b in trip["bookings"]) if trip["bookings"] else None


def is_estimated(trip: dict, booking: dict) -> bool:
    return any((train := train_of(trip, d, key)) and train.estimated for d, key in booking["trains"].items())


def gaps(trip: dict) -> list[str]:
    notes = []
    for direction in directions(trip):
        for operator, check in trip["checks"][direction].items():
            if check["status"] not in ("ok", "no_trains", "not_served"):
                notes.append(f"{operator} {DIRECTION_WORDS[direction]}: {STATUS_WORDS.get(check['status'], check['status'])}"
                             + (", uso los precios anteriores" if check["status"] not in VALID_STATUS and any(
                                 t["operator"] == operator for t in trip["trains"][direction]) else ""))
    return notes


def trip_number(plan: dict, n: int) -> dict:
    for trip in plan["trips"]:
        if trip["n"] == n:
            return trip
    raise UsageError(f"El plan {plan['name']!r} no tiene el viaje {n}.")


def above_limit(plan: dict, trip: dict, direction: str, train: Train) -> bool:
    limit = plan["max_price_cents"]
    return (limit is not None and direction not in trip.get("no_limit", [])
            and train.cheapest.total_cents > limit * plan["adults"])


def pin(plan: dict, trip: dict, direction: str, service: str, no_limit: bool = False) -> None:
    trip["auto_pins"] = [d for d in trip.get("auto_pins", []) if d != direction]
    if direction not in free_directions(trip):
        raise UsageError(f"El viaje {trip['n']} tiene una compra abierta o pagada. No se puede cambiar.")
    free = [d for d in trip.get("no_limit", []) if d != direction]
    if service == "auto":
        trip["pins"].pop(direction, None)
        trip["no_limit"] = free
        return
    wanted = service.lower().lstrip("0")
    hits = [t for t in map(Train.from_dict, trip["trains"][direction])
            if wanted in (t.key.lower(), t.service.lstrip("0"), f"{t.leaves:%H:%M}".lstrip("0"))
            or service.lower() == f"{t.operator}:{t.leaves:%H:%M}"]
    if len(hits) != 1:
        problem = "Ningún tren coincide con" if not hits else "Varios trenes coinciden con"
        options = ", ".join(f"{t.operator}:{t.leaves:%H:%M}" for t in (hits or map(Train.from_dict,
                                                                                 trip["trains"][direction])))
        raise UsageError(f"{problem} {service!r}. Opciones: {options or 'ninguna'}.")
    if not hits[0].cheapest:
        raise UsageError(f"El tren {service!r} está completo.")
    if reason := rejection(plan, trip, direction, hits[0]):
        raise UsageError(f"Ese tren {reason}. Elige otro tren.")
    if not no_limit and above_limit(plan, {}, direction, hits[0]):
        raise UsageError(f"Ese tren cuesta {euros(hits[0].cheapest.total_cents)} y supera el máximo del plan. "
                         "Añade --sin-maximo si lo quieres de todos modos.")
    trip["pins"][direction] = hits[0].key
    trip["no_limit"] = free + [direction] * no_limit


def set_iryo(plan: dict, trip: dict, direction: str, trains: list[Train]) -> None:
    trip["trains"][direction] = [t for t in trip["trains"][direction] if t["operator"] != "iryo"]
    rule = Rule.parse(plan[direction])
    inside = [t for t in trains if rule.window.contains(t.leaves)]
    for train in inside:
        discounts.estimate(train, cards_of(plan))
    trip["trains"][direction] += [t.to_dict() for t in inside]
    trip["checks"][direction]["iryo"] = {"status": "ok" if inside else "no_trains", "message": None}
    choose(plan, trip)


def save(plan: dict) -> None:
    store.save_plan(plan)
