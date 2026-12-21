import time
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Annotated, Optional

import typer

from trenes import ics
from trenes.core.errors import UsageError
from trenes.core.models import Train, known, useful
from trenes.core.plans import Direction, FlexibleSearch, Plan, Trip
from trenes.core.schedule import (
    Rule,
    day_text,
    expand,
    month_range,
    parse_day,
    parse_time,
)
from trenes.planning import planner
from trenes.storage import cache, store

from .common import (
    Adults,
    Babies,
    Children,
    Complete,
    Destination,
    Direct,
    Discounts,
    For,
    Fresh,
    Json,
    OneTrip,
    Operators,
    Origin,
    PlanName,
    Times,
    TripNumber,
    emit,
    operator_list,
    out,
    party,
    progress,
    remember,
    route,
)
from .display import print_times, print_trains, show_plan
from .iryo import fill_iryo


def complete_plan(name: str) -> Plan:
    def ask() -> None:
        with store.lock():
            doc = store.load_plan(name)
            planner.refresh(doc, list(filter(planner.needs_iryo, doc["trips"])), progress, False, operators=["iryo"])
            planner.save(doc)
            remember(doc)

    if "iryo" in store.load_plan(name)["operators"]:
        fill_iryo(lambda: sum(map(planner.needs_iryo, store.load_plan(name)["trips"])), ask)
    return store.load_plan(name)


def create_plan(origin: str, destination: str, outbound: str | None, inbound: str | None, month: str | None,
                start: str | None, end: str | None, people: str | None, adults: int | None, cards: str | None,
                max_price: float | None, prefer: str, arrive: str | None, direct: bool, operators: str | None,
                name: str | None, replace: bool, fresh: bool, times: bool,
                planned: Callable[[date], str | None] = lambda day: None, children: int | None = None,
                babies: int | None = None, flexible: FlexibleSearch | None = None, budget_cents: int | None = None,
                profile: str | None = None) -> Plan:
    if not outbound:
        raise UsageError("Falta la ida. Por ejemplo: --ida viernes@tarde")
    if bool(month) == bool(start and end):
        raise UsageError("Usa --mes, o --desde y --hasta juntos.")
    first, last = month_range(month) if month else (parse_day(known(start)), parse_day(known(end)))
    a, b = route(origin, destination)
    go, ret = Rule.parse(outbound), Rule.parse(inbound) if inbound else None
    days = expand(go, ret, first, last)
    if not days:
        raise UsageError("Ninguna fecha de este periodo cumple la regla.")
    taken = {day: other for day, _ in days if (other := planned(day))}
    days = [(day, ret) for day, ret in days if day not in taken]
    if not days:
        raise UsageError(f"Esas fechas ya están en: {', '.join(dict.fromkeys(taken.values()))}. "
                         "Elige otro mes con --mes, o usa `trenes actualizar`.")
    if len(days) > 31:
        raise UsageError("Un plan admite 31 viajes como máximo. Usa un periodo más corto.")
    every = [d for pair in days for d in pair if d]
    ids, travellers, kid_count, baby_count, kid_ids = party(people, adults, cards, children, babies, every)
    title = store.check_name(name or f"{a.code}-{b.code}-{first:%Y-%m}".replace(" ", ""))
    with store.lock():
        if saved := store.existing_plan(title):
            if not replace:
                raise UsageError(f"El plan {saved!r} ya existe. Usa --reemplazar u otro --nombre.")
            if any(planner.is_locked(t) for t in store.load_plan(saved)["trips"]):
                raise UsageError(f"El plan {saved!r} tiene compras abiertas o pagadas. Usa otro --nombre.")
            title = saved
        doc = planner.new_plan(title, a, b, go, ret, days, ids, travellers, max_price, prefer, operator_list(operators),
                               direct, kid_count, baby_count, kid_ids)
        if flexible is not None:
            doc["flexible"] = flexible
        if budget_cents is not None:
            doc["budget_cents"] = budget_cents
        if profile is not None:
            doc["profile"] = profile
        doc["arrive_by"] = f"{parse_time(arrive):%H:%M}" if arrive else None
        stats, begun = cache.Stats(), time.monotonic()
        planner.refresh(doc, doc["trips"], progress, fresh, stats)
        planner.save(doc)
        remember(doc)
    if times:
        print_times(stats, begun)
    return doc


def plan(origin: Origin, destination: Destination,
         outbound: Annotated[Optional[str], typer.Option("--ida", "--out",
                                                         help="viernes@tarde o viernes@16:00-21:00")] = None,
         inbound: Annotated[Optional[str], typer.Option("--vuelta", "--back", help="domingo@noche")] = None,
         month: Annotated[Optional[str], typer.Option("--mes", "--month", help="febrero o 2027-02")] = None,
         start: Annotated[Optional[str], typer.Option("--desde", "--from", help="Primera fecha, en lugar de --mes.")] = None,
         end: Annotated[Optional[str], typer.Option("--hasta", "--to", help="Última fecha, en lugar de --mes.")] = None,
         people: For = None, adults: Adults = None, cards: Discounts = None,
         max_price: Annotated[Optional[float], typer.Option("--max", "--max-price", min=1,
                                                            help="Euros por persona y trayecto, con descuento.")] = None,
         prefer: Annotated[str, typer.Option("--prefiere", "--prefer",
                                             help="mejor, precio, rapido, primero o ultimo")] = "mejor",
         arrive: Annotated[Optional[str], typer.Option("--llega-antes", "--arrive-by",
                                                       help="Última llegada, HH:MM, en cada trayecto.")] = None,
         direct: Direct = False, operators: Operators = None,
         name: Annotated[Optional[str], typer.Option("--nombre", "--name", help="Nombre del plan.")] = None,
         replace: Annotated[bool, typer.Option("--reemplazar", "--replace", help="Cambia un plan que ya existe.")] = False,
         complete: Complete = False, fresh: Fresh = False, times: Times = False, as_json: Json = False,
         children: Children = None, babies: Babies = None) -> None:
    """Planifica el mismo viaje en muchas fechas."""
    doc = create_plan(origin, destination, outbound, inbound, month, start, end, people, adults, cards, max_price, prefer,
                      arrive, direct, operators, name, replace, fresh, times, children=children, babies=babies)
    if complete:
        doc = complete_plan(doc["name"])
    emit(doc) if as_json else show_plan(doc)


def plans(as_json: Json = False) -> None:
    """Lista los planes guardados."""
    names = store.plan_names()
    if as_json:
        return emit(names)
    if not names:
        print("No hay planes. Crea uno con `trenes plan`.")
    for item in names:
        print(item)


def plan_view(name: str, trip: int | None = None) -> Plan | Trip:
    doc = store.load_plan(name)
    return planner.trip_number(doc, trip) if trip else doc


def show(name: PlanName, trip: OneTrip = None,
         as_json: Json = False) -> None:
    """Muestra un plan, o todos los trenes de un viaje."""
    if as_json:
        return emit(plan_view(name, trip))
    doc = store.load_plan(name)
    if not trip:
        return show_plan(doc)
    item = planner.trip_number(doc, trip)
    for direction in planner.directions(item):
        trains = useful([Train.from_dict(t) for t in item["trains"][direction]])
        chosen = next((bk["trains"][direction] for bk in item["bookings"] if direction in bk["trains"]), None)
        print_trains(trains, f"Viaje {trip}, {planner.DIRECTION_WORDS[direction]}, {day_text(date.fromisoformat(known(item[direction])), True)}", chosen)
    out.print(f"Cambia un tren con `trenes editar {name} --viaje {trip} --ida renfe:18:27`.")


def edit(name: PlanName, trip: TripNumber,
         skip: Annotated[Optional[bool], typer.Option("--saltar/--mantener", "--skip/--keep",
                                                      help="Quita o recupera el viaje.")] = None,
         outbound: Annotated[Optional[str], typer.Option("--ida", "--out", help="renfe:18:27, o auto")] = None,
         inbound: Annotated[Optional[str], typer.Option("--vuelta", "--back", help="ouigo:20:28, o auto")] = None,
         no_limit: Annotated[bool, typer.Option("--sin-maximo", help="Acepta un tren que supera el máximo.")] = False,
         as_json: Json = False) -> None:
    """Salta un viaje o elige otro tren."""
    doc = change_trip(name, trip, skip, outbound, inbound, no_limit)
    emit(doc) if as_json else show_plan(doc)


def change_trip(name: str, trip: int, skip: bool | None, outbound: str | None, inbound: str | None,
                no_limit: bool) -> Plan:
    with store.lock():
        doc = store.load_plan(name)
        item = planner.trip_number(doc, trip)
        if skip and planner.is_locked(item):
            raise UsageError(f"El viaje {trip} tiene una compra abierta o pagada. No se puede saltar.")
        if skip is not None:
            item["skip"] = skip
        pins: tuple[tuple[Direction, str | None], ...] = (("out", outbound), ("back", inbound))
        for direction, service in pins:
            if service:
                if direction == "back" and not item["back"]:
                    raise UsageError("Este viaje no tiene vuelta.")
                planner.pin(doc, item, direction, service, no_limit)
        planner.choose(doc, item)
        planner.save(doc)
    return doc


def refresh_trips(name: str, trip: int | None, operators: str | None) -> Plan:
    chosen = operator_list(operators) if operators else None
    with store.lock():
        doc = store.load_plan(name)
        items = [planner.trip_number(doc, trip)] if trip else [t for t in doc["trips"] if not t["skip"]]
        planner.refresh(doc, items, progress, operators=chosen)
        planner.save(doc)
        remember(doc)
    return doc


def refresh(name: PlanName, complete: Complete = False, as_json: Json = False, trip: OneTrip = None,
            operators: Operators = None) -> None:
    """Busca otra vez los viajes sin comprar."""
    doc = refresh_trips(name, trip, operators)
    if complete:
        doc = complete_plan(doc["name"])
    emit(doc) if as_json else show_plan(doc)


def calendar_file(name: PlanName,
                  everything: Annotated[bool, typer.Option("--todo", help="También los viajes sin pagar.")] = False,
                  target: Annotated[Optional[Path], typer.Option("--archivo", help="Archivo de salida.")] = None) -> None:
    """Crea un archivo .ics con los trenes pagados."""
    print(f"Calendario guardado en {write_calendar(name, everything, target)}.")


def write_calendar(name: str, everything: bool, target: Path | None) -> Path:
    doc = store.load_plan(name)
    if not everything and not any(bk["state"] == "paid" for t in doc["trips"] for bk in t["bookings"]):
        raise UsageError("No hay viajes pagados. Añade --todo para incluir los demás.")
    target = target or Path(f"{doc['name']}.ics")
    text = ics.calendar(doc, only_paid=not everything)
    try:
        target.write_bytes(text.encode("utf-8"))
    except OSError:
        raise UsageError(f"No se puede escribir {target}. Comprueba que la carpeta existe y que es un archivo.") from None
    return target
