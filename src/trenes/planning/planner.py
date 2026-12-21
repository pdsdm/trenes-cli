from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from trenes.core import discounts, schedule
from trenes.core.errors import TrenesError, UsageError
from trenes.core.models import OPERATORS, SearchResult, Train, euros, known
from trenes.core.plans import Booking, Direction, Plan, Trip, check_status, kids_of
from trenes.core.schedule import MADRID, Rule, Window, parse_day, parse_time
from trenes.core.stations import Station, iryo_serves, normalise, resolve
from trenes.operators import iryo, ouigo, renfe
from trenes.storage import cache, copies, quota, store

PREFERENCES = ("best", "price", "fastest", "earliest", "latest")
PREFERENCE_WORDS = {"mejor": "best", "precio": "price", "rapido": "fastest", "primero": "earliest", "ultimo": "latest"}
DIRECTIONS: tuple[Direction, ...] = ("out", "back")
IRYO_TABS = 4
CENTS_PER_HOUR = 1200
CENTS_PER_CHANGE = 1000
CENTS_PER_BOOKING = 300
DIRECTION_WORDS: dict[Direction, str] = {"out": "ida", "back": "vuelta"}
STATUS_WORDS = {"not_checked": "sin consultar", "blocked": "consulta rechazada", "upstream_unavailable": "no responde",
                "api_changed": "formato cambiado"}
VALID_STATUS = ("ok", "no_trains", "not_served", "not_checked")
ANSWERED = ("ok", "no_trains", "not_served")
BROKEN = ("failed", "blocked", "upstream_unavailable", "api_changed")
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
    children: int = 0
    babies: int = 0

    @property
    def adults(self) -> int:
        return len(self.cards)

    @property
    def kids_key(self) -> list[int]:
        return [self.children, self.babies] if self.children or self.babies else []

    def leg(self, direction: Direction) -> tuple[Station, Station, date, Window]:
        if direction == "out":
            return self.origin, self.destination, self.day, self.out_window
        return self.destination, self.origin, known(self.back), self.back_window


Found = dict[Direction, list[SearchResult]]
Days = dict[Direction, str | None]


def notify(progress, event: str, *args) -> None:
    hook = getattr(progress, event, None)
    if hook:
        hook(*args)


def search(requests: list[Request], operators: list[str], progress=lambda text: None, fresh: bool = True,
           stats: cache.Stats | None = None, stop_when_blocked: bool = False, live: bool = False) -> list[Found]:
    session = cache.Session(fresh, stats)
    found: list[Found] = [{"out": [], "back": []} for _ in requests]
    refused: set[str] = set()

    def is_stopped(operator: str, index: int, directions: tuple[Direction, ...]) -> bool:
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

    def renfe_one(client, index: int, direction: Direction) -> None:
        if is_stopped("renfe", index, (direction,)):
            return
        r = requests[index]
        origin, destination, day, window = r.leg(direction)
        key = ["renfe", origin.code, destination.code, day.isoformat(), str(window), r.adults, *r.kids_key]
        result = session.get(key, lambda: [renfe.search(client, origin, destination, day, r.adults, window,
                                                        r.children)])[0]
        note_refusal(result)
        for train in result.trains:
            discounts.estimate(train, r.cards, discounts.is_abroad(origin, destination), r.children)
        found[index][direction].append(result)
        progress(f"Renfe {day}")

    def renfe_all() -> None:
        client = renfe.Client()
        try:
            jobs = [(i, d) for i, r in enumerate(requests) for d in DIRECTIONS if d == "out" or r.back]
            with ThreadPoolExecutor(2) as pool:
                list(pool.map(lambda job: renfe_one(client, *job), jobs))
        finally:
            client.close()

    def ouigo_all() -> None:
        with ouigo.Client() as client:
            for index, r in enumerate(requests):
                if is_stopped("ouigo", index, DIRECTIONS):
                    continue
                key = ["ouigo", r.origin.code, r.destination.code, r.day.isoformat(),
                       r.back.isoformat() if r.back else None, r.cards, *r.kids_key]
                results = session.get(key, lambda: ouigo.search(client, r.origin, r.destination, r.day, r.back, r.cards,
                                                                r.children, r.babies))
                for direction, window, result in zip(DIRECTIONS, (r.out_window, r.back_window), results):
                    note_refusal(result)
                    result.trains = [t for t in result.trains if window.contains(t.leaves)]
                    if result.status == "ok" and not result.trains:
                        result.status = "no_trains"
                    found[index][direction].append(result)
                progress(f"Ouigo {r.day}")

    def iryo_ask(browser, origin: Station, destination: Station, day: date, adults: int, children: int = 0) -> SearchResult:
        if iryo_serves(origin, destination):
            if not quota.use(force=live):
                free = quota.free_at() or cache.now()
                return SearchResult("iryo", day, "not_checked",
                                    message=f"Iryo limita las consultas. Repite el comando a partir de las "
                                            f"{free.astimezone(MADRID) + timedelta(minutes=1):%H:%M}.")
        result = iryo.search(browser, origin, destination, day, adults + children)
        if children:
            for train in result.trains:
                train.estimated = True
        if result.status == "blocked":
            quota.block()
        return result

    def iryo_one(browser, index: int, direction: Direction) -> None:
        r = requests[index]
        origin, destination, day, window = r.leg(direction)
        key = iryo_key(index, direction)
        copy = None if live else copies.find(origin, destination, day, window, r.cards, r.children)
        if copy and copy.fetched_at and (not fresh or cache.now() - datetime.fromisoformat(copy.fetched_at) < cache.VALID_FOR):
            result = copy
        else:
            result = session.get(key, lambda: [iryo_ask(browser, origin, destination, day, r.adults, r.children)])[0]
            if result.status not in ANSWERED and not live:
                saved = copy or next(iter(cache.read(key) or []), None)
                if saved:
                    saved.message = result.message
                    result = saved
        if result is not copy:
            result.trains = [t for t in result.trains if window.contains(t.leaves)]
            for train in result.trains:
                discounts.estimate(train, r.cards, discounts.is_abroad(origin, destination), r.children)
            if result.status == "ok" and not result.trains:
                result.status = "no_trains"
        found[index][direction].append(result)
        progress(f"Iryo {day}")

    def iryo_key(index: int, direction: Direction) -> list:
        r = requests[index]
        a, b, day, _ = r.leg(direction)
        return ["iryo", a.code, b.code, day.isoformat(), r.adults, *([r.children] if r.children else [])]

    def iryo_age(job: tuple[int, Direction]) -> str:
        saved = cache.read(iryo_key(*job))
        return saved[0].fetched_at or "" if saved else ""

    def iryo_all() -> None:
        jobs = [(i, d) for i, r in enumerate(requests) for d in DIRECTIONS if d == "out" or r.back]
        with iryo.browser() as browser:
            with ThreadPoolExecutor(IRYO_TABS) as pool:
                list(pool.map(lambda job: iryo_one(browser, *job), sorted(jobs, key=iryo_age)))

    def missing(operator: str, err: Exception) -> None:
        kind = err.kind if isinstance(err, TrenesError) else "upstream_unavailable"
        text = err.message if isinstance(err, TrenesError) else f"{operator.capitalize()} ha fallado ({type(err).__name__})."
        for index, r in enumerate(requests):
            for direction in DIRECTIONS:
                day = r.day if direction == "out" else r.back
                if day and not any(x.operator == operator and x.day == day for x in found[index][direction]):
                    found[index][direction].append(SearchResult(operator, day, kind, message=text))

    notify(progress, "start", [o for o in OPERATORS if o in operators])
    try:
        with ThreadPoolExecutor(3) as pool:
            jobs = [(name, pool.submit(f)) for name, f in (("renfe", renfe_all), ("ouigo", ouigo_all), ("iryo", iryo_all))
                    if name in operators]
            for name, job in jobs:
                try:
                    job.result()
                except Exception as err:
                    missing(name, err)
        for results in found:
            for direction in DIRECTIONS:
                for x in results[direction]:
                    if x.status in BROKEN:
                        notify(progress, "fail", x.operator, x.message or STATUS_WORDS.get(x.status, x.status))
    finally:
        notify(progress, "finish")
    for results in found:
        for direction in DIRECTIONS:
            results[direction].sort(key=lambda x: OPERATORS.index(x.operator))
    return found


def iryo_missing(trip: Trip, direction: Direction) -> bool:
    return check_status(trip, direction, "iryo", "not_served") not in ANSWERED


def stations(plan: Plan) -> tuple[Station, Station]:
    return resolve(plan["origin"]), resolve(plan["destination"])


def update_cards(plan: Plan) -> None:
    cards = store.saved_cards(plan)
    if cards == discounts.cards_of(plan):
        return
    plan["cards"] = cards
    for trip in plan["trips"]:
        for direction in free_directions(trip):
            if any(t["operator"] == "iryo" for t in trip["trains"][direction]):
                trip["trains"][direction] = [t for t in trip["trains"][direction] if t["operator"] != "iryo"]
                trip["checks"][direction]["iryo"] = {"status": "not_checked", "message": None}


def _window(plan: Plan, direction: Direction) -> Window:
    return Rule.parse(known(plan[direction])).window


def request_for(plan: Plan, days: Days, wanted: list[Direction] | None = None) -> Request:
    origin, destination = stations(plan)
    kids = kids_of(plan)
    if wanted == ["back"]:
        return Request(destination, origin, parse_day(known(days["back"])), None, _window(plan, "back"), Window(),
                       discounts.cards_of(plan), *kids)
    if wanted == ["out"]:
        return Request(origin, destination, parse_day(known(days["out"])), None, _window(plan, "out"), Window(),
                       discounts.cards_of(plan), *kids)
    back = days["back"]
    return Request(origin, destination, parse_day(known(days["out"])), parse_day(back) if back else None,
                   _window(plan, "out"), _window(plan, "back") if plan["back"] else Window(),
                   discounts.cards_of(plan), *kids)


def new_plan(name: str, origin: Station, destination: Station, out: Rule, back: Rule | None,
             days: list[tuple[date, date | None]], people: list[str], cards: list[str | None], max_price: float | None,
             prefer: str, operators: list[str], direct: bool = False, children: int = 0, babies: int = 0,
             kid_people: list[str] | None = None) -> Plan:
    prefer = PREFERENCE_WORDS.get(normalise(prefer), prefer)
    if prefer not in PREFERENCES:
        raise UsageError(f"{prefer!r} no es una preferencia. Usa {', '.join(PREFERENCE_WORDS)}.")
    plan: Plan = {
        "version": 1, "name": name, "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "origin": origin.code, "destination": destination.code, "out": str(out), "back": str(back) if back else None,
        "people": people, "adults": len(cards), "cards": cards, "max_price_cents": round(max_price * 100) if max_price else None,
        "prefer": prefer, "operators": operators, "direct": direct,
        "trips": [{"n": n, "out": a.isoformat(), "back": b.isoformat() if b else None, "skip": False, "pins": {},
                   "trains": {"out": [], "back": []}, "checks": {"out": {}, "back": {}}, "bookings": []}
                  for n, (a, b) in enumerate(days, 1)],
    }
    if children or babies:
        plan.update({"children": children, "babies": babies, "kid_people": kid_people or []})
    return plan


def search_trips(plan: Plan, jobs: list[tuple[Days, list[Direction]]], operators: list[str],
                 progress=lambda text: None, fresh: bool = True, stats: cache.Stats | None = None,
                 live: bool = False) -> list[Found]:
    options = {"live": True} if live else {}
    found = search([request_for(plan, days, wanted) for days, wanted in jobs], operators, progress, fresh, stats,
                   **options)
    return [{"out": [], "back": results["out"]} if wanted == ["back"] else results
            for (_, wanted), results in zip(jobs, found)]


def apply_results(plan: Plan, trip: Trip, results: Found) -> None:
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


def needs_iryo(trip: Trip) -> bool:
    today, oldest = schedule.today().isoformat(), cache.now() - cache.IRYO_VALID_FOR
    return not trip["skip"] and any(
        iryo_missing(trip, d) or any(t["operator"] == "iryo" and t.get("fetched_at")
                                     and datetime.fromisoformat(t["fetched_at"]) <= oldest for t in trip["trains"][d])
        for d in free_directions(trip) if known(trip[d]) >= today)


def refresh(plan: Plan, trips: list[Trip], progress=lambda text: None, fresh: bool = True,
            stats: cache.Stats | None = None, operators: list[str] | None = None) -> None:
    update_cards(plan)
    now = schedule.today().isoformat()
    jobs = [(t, [d for d in free_directions(t) if known(t[d]) >= now]) for t in trips]
    jobs = [(t, wanted) for t, wanted in jobs if wanted]
    asked: list[tuple[Days, list[Direction]]] = [({"out": t["out"], "back": t["back"]}, wanted) for t, wanted in jobs]
    for (trip, _), results in zip(jobs, search_trips(plan, asked, operators or plan["operators"], progress, fresh, stats)):
        apply_results(plan, trip, results)


def is_locked(trip: Trip) -> bool:
    return any(b["state"] in LOCKED for b in trip["bookings"])


def directions(trip: Trip) -> list[Direction]:
    return ["out", "back"] if trip["back"] else ["out"]


def free_directions(trip: Trip) -> list[Direction]:
    locked = {d for b in trip["bookings"] if b["state"] in LOCKED for d in b["trains"]}
    return [d for d in directions(trip) if d not in locked]


def locked_bookings(trip: Trip) -> list[Booking]:
    return [b for b in trip["bookings"] if b["state"] in LOCKED]


def pending_bookings(trip: Trip) -> list[Booking]:
    return [b for b in trip["bookings"] if b["state"] not in LOCKED]


def connects(trip: Trip, direction: Direction, train: Train) -> bool:
    for booking in locked_bookings(trip):
        for other, key in booking["trains"].items():
            bought = train_of(trip, other, key)
            if bought and not (train.arrives < bought.leaves if direction == "out" else train.leaves > bought.arrives):
                return False
    return True


def is_complete(trip: Trip) -> bool:
    return {d for b in trip["bookings"] for d in b["trains"]} == set(directions(trip))


def _latest(limit: str, trip: Trip, direction: Direction) -> datetime:
    return datetime.combine(parse_day(known(trip[direction])), parse_time(limit), MADRID)


def rejection(plan: Plan, trip: Trip, direction: Direction, train: Train) -> str | None:
    if (limit := plan.get("arrive_by")) and train.arrives > (latest := _latest(limit, trip, direction)):
        arrives = train.arrives.astimezone(MADRID)
        if arrives.date() == latest.date():
            return f"llega a las {arrives:%H:%M} y el límite es {latest:%H:%M}"
        return (f"llega el {schedule.day_text(arrives.date())} a las {arrives:%H:%M} y el límite es "
                f"{schedule.day_text(latest.date())} a las {latest:%H:%M}")
    if plan.get("direct") and train.changes:
        return "tiene transbordo y el plan es solo de trenes directos"
    return None


def candidates(plan: Plan, trip: Trip, direction: Direction) -> list[Train]:
    trains = [Train.from_dict(t) for t in trip["trains"][direction]]
    trains = [t for t in trains if t.cheapest and t.operator in plan["operators"] and not rejection(plan, trip, direction, t)]
    if pin := trip["pins"].get(direction):
        return [t for t in trains if t.key == pin and not above_limit(plan, trip, direction, t)]
    return [t for t in trains if not above_limit(plan, None, direction, t)]


def _score(prefer: str, trains: tuple[Train, ...], adults: int, bookings: int = 1) -> tuple:
    total = sum(t.cents for t in trains)
    minutes = sum(t.minutes for t in trains)
    clock = sum(t.leaves.hour * 60 + t.leaves.minute for t in trains)
    comfort = minutes * CENTS_PER_HOUR // 60 + sum(t.changes for t in trains) * CENTS_PER_CHANGE
    order = {"best": (total + comfort * adults + bookings * CENTS_PER_BOOKING, total),
             "price": (total, bookings, minutes), "fastest": (minutes, total, bookings),
             "earliest": (clock, total, bookings), "latest": (-clock, total, bookings)}
    return (*order[prefer], tuple(t.key for t in trains))


def one_booking(trip: Trip, operator: str) -> bool:
    return operator in ("ouigo", "iryo") or operator == "renfe" and renfe.same_shop(parse_day(trip["out"]), parse_day(known(trip["back"])))


def payments(trip: Trip, trains: tuple[Train, ...]) -> int:
    together = len(trains) == 2 and trains[0].operator == trains[1].operator and one_booking(trip, trains[0].operator)
    return 1 if together else len(trains)


def _best_by_operator(plan: Plan, trains: list[Train]) -> list[Train]:
    best: dict[str, tuple[tuple, Train]] = {}
    for train in trains:
        score = _score(plan["prefer"], (train,), plan["adults"])
        if train.operator not in best or score < best[train.operator][0]:
            best[train.operator] = score, train
    return [train for _, train in best.values()]


def choose(plan: Plan, trip: Trip) -> None:
    free = free_directions(trip)
    if not free:
        return
    locked = locked_bookings(trip)
    out = candidates(plan, trip, "out") if "out" in free else []
    back = candidates(plan, trip, "back") if "back" in free else []
    sides: tuple[tuple[Direction, list[Train]], ...] = ("out", out), ("back", back)
    options: list[tuple[Train, ...]]
    if locked:
        options = [(t,) for d, trains in sides for t in trains if connects(trip, d, t)]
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
    groups: list[list[tuple[Direction, Train]]] = []
    for direction, train in zip(free, best):
        if groups and groups[-1][0][1].operator == train.operator and one_booking(trip, train.operator):
            groups[-1].append((direction, train))
        else:
            groups.append([(direction, train)])
    trip["bookings"] = locked + [{
        "operator": group[0][1].operator, "trains": {d: t.key for d, t in group},
        "total_cents": sum(t.cents for _, t in group), "state": "planned", "locator": None,
        "updated": None,
    } for group in groups]


def unchecked(plan: Plan, trip: Trip, direction: Direction) -> str | None:
    names = [o.capitalize() for o in plan["operators"]
             if check_status(trip, direction, o, "") == "not_checked"]
    return f"{' y '.join(names)} sin consultar" if names else None


def problem(plan: Plan, trip: Trip, direction: Direction) -> str | None:
    if candidates(plan, trip, direction):
        return None
    if direction in trip["pins"]:
        train = train_of(trip, direction, trip["pins"][direction])
        if not train or not train.cheapest or train.operator not in plan["operators"]:
            return "tu tren elegido no está disponible"
        reason = rejection(plan, trip, direction, train)
        return f"tu tren elegido {reason or f'cuesta {euros(train.cents)} y supera el máximo'}"
    trains = [Train.from_dict(t) for t in trip["trains"][direction]]
    if not trains:
        failed = any(c["status"] not in ("ok", "no_trains", "not_served", "not_checked")
                     for c in trip["checks"][direction].values())
        return "búsqueda fallida" if failed else unchecked(plan, trip, direction) or "sin trenes en la franja"
    priced = [t for t in trains if t.cheapest and not (plan.get("direct") and t.changes)]
    if (limit := plan.get("arrive_by")) and priced:
        latest = _latest(limit, trip, direction)
        priced = [t for t in priced if t.arrives <= latest]
        if not priced:
            return f"todos llegan después de las {limit}"
    if not priced:
        return "sin trenes directos" if any(t.cheapest for t in trains) else "todo completo"
    return f"desde {euros(min(t.cents for t in priced))}"


def best_single(plan: Plan, trip: Trip, direction: Direction) -> Train | None:
    return min(candidates(plan, trip, direction), key=lambda t: _score(plan["prefer"], (t,), plan["adults"]),
               default=None)


def train_of(trip: Trip, direction: Direction, key: str) -> Train | None:
    return next((Train.from_dict(t) for t in trip["trains"][direction] if t["key"] == key), None)


def total(trip: Trip) -> int | None:
    return sum(b["total_cents"] for b in trip["bookings"]) if trip["bookings"] else None


def is_estimated(trip: Trip, booking: Booking) -> bool:
    return any((train := train_of(trip, d, key)) and train.estimated for d, key in booking["trains"].items())


def gaps(trip: Trip) -> list[str]:
    notes = []
    for direction in directions(trip):
        for operator, check in trip["checks"][direction].items():
            if check["status"] not in ("ok", "no_trains", "not_served"):
                notes.append(f"{operator} {DIRECTION_WORDS[direction]}: {STATUS_WORDS.get(check['status'], check['status'])}"
                             + (", uso los precios anteriores" if check["status"] not in VALID_STATUS and any(
                                 t["operator"] == operator for t in trip["trains"][direction]) else ""))
    return notes


def trip_number(plan: Plan, n: int) -> Trip:
    for trip in plan["trips"]:
        if trip["n"] == n:
            return trip
    raise UsageError(f"El plan {plan['name']!r} no tiene el viaje {n}.")


def above_limit(plan: Plan, trip: Trip | None, direction: Direction, train: Train) -> bool:
    limit = plan["max_price_cents"]
    return (limit is not None and direction not in (trip.get("no_limit", []) if trip else [])
            and train.cents > limit * (plan["adults"] + kids_of(plan)[0]))


def pin(plan: Plan, trip: Trip, direction: Direction, service: str, no_limit: bool = False) -> None:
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
    if not no_limit and above_limit(plan, None, direction, hits[0]):
        raise UsageError(f"Ese tren cuesta {euros(hits[0].cents)} y supera el máximo del plan. "
                         "Añade --sin-maximo si lo quieres de todos modos.")
    trip["pins"][direction] = hits[0].key
    trip["no_limit"] = free + [direction] * no_limit


def set_iryo(plan: Plan, trip: Trip, direction: Direction, trains: list[Train]) -> None:
    trip["trains"][direction] = [t for t in trip["trains"][direction] if t["operator"] != "iryo"]
    window = _window(plan, direction)
    inside = [t for t in trains if window.contains(t.leaves)]
    for train in inside:
        discounts.estimate(train, discounts.cards_of(plan))
    trip["trains"][direction] += [t.to_dict() for t in inside]
    trip["checks"][direction]["iryo"] = {"status": "ok" if inside else "no_trains", "message": None}
    choose(plan, trip)


def save(plan: Plan) -> None:
    store.save_plan(plan)


def coverage(results: list[SearchResult]) -> dict[str, dict]:
    report: dict[str, dict] = {}
    for operator in OPERATORS:
        own = [r for r in results if r.operator == operator]
        if not own:
            continue
        asked = [r for r in own if r.status != "not_checked"]
        failed = [r for r in asked if r.status not in ANSWERED]
        status = "not_checked" if not asked else "failed" if len(failed) == len(asked) else "partial" if failed else "ok"
        report[operator] = {"status": status, "failed": [
            {"date": r.day.isoformat(), "status": r.status, "message": r.message} for r in failed]}
    return report
