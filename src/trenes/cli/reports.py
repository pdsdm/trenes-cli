from typing import Any

from rich import box
from rich.table import Table

from trenes.core.errors import UsageError
from trenes.core.models import OPERATORS, euros, known
from trenes.core.plans import Plan
from trenes.core.schedule import WEEKDAYS, day_text
from trenes.core.stations import title_name
from trenes.planning import advice, planner
from trenes.storage import history, store

from .common import Json, OneTrip, PlanName, emit, out
from .display import label, price_text, print_ages, train_text


def history_items(name: str, trip: int | None) -> tuple[Plan, list[history.Change]]:
    doc = store.load_plan(name)
    items = history.changes(doc)
    if trip:
        planner.trip_number(doc, trip)
        items = [i for i in items if i.trip == trip]
    if not items:
        raise UsageError(f"Todavía no hay precios guardados. Ejecuta `trenes actualizar {name}`.")
    return doc, items


def history_data(name: str, trip: int | None = None) -> dict[str, Any]:
    doc, items = history_items(name, trip)
    return {"plan": doc["name"], "changes": [
        {"trip": i.trip, "direction": i.direction, "train": i.key, "first_cents": i.first_cents,
         "previous_cents": i.previous_cents, "current_cents": i.current_cents, "lowest_cents": i.lowest_cents,
         "observations": i.observations, "first_seen": i.first_seen.isoformat(),
         "last_seen": i.last_seen.isoformat(), "estimated": i.estimated} for i in items]}


def price_history(name: PlanName, trip: OneTrip = None, as_json: Json = False) -> None:
    """Muestra cómo han cambiado los precios del plan."""
    if as_json:
        return emit(history_data(name, trip))
    doc, items = history_items(name, trip)
    table = Table("#", "Tren", "Primero", "Ahora", "Mínimo", "Consultas", "Desde", box=box.SIMPLE_HEAD, pad_edge=False)
    for item in items:
        colour = "green" if item.current_cents < item.first_cents else "red" if item.current_cents > item.first_cents else "white"
        train = known(planner.train_of(planner.trip_number(doc, item.trip), item.direction, item.key))
        table.add_row(str(item.trip), f"{planner.DIRECTION_WORDS[item.direction]} {day_text(train.leaves.date())} {train_text(train)}",
                      euros(item.first_cents, item.estimated), f"[{colour}]{euros(item.current_cents, item.estimated)}[/]",
                      euros(item.lowest_cents, item.estimated), str(item.observations), day_text(item.first_seen.date()))
    out.print(table)


def verdict_text(item: advice.Advice, short: bool = False) -> str:
    if item.verdict == "insufficient":
        return "[dim]Datos insuficientes[/dim]"
    if item.verdict == "normal":
        return "Precio normal"
    gap = f"{item.percent:+} %" if short else (f"{abs(known(item.percent))} % por {'debajo' if item.verdict == 'low' else 'encima'} "
                                               "de la mediana")
    return f"[green]Comprar[/green] · {gap}" if item.verdict == "low" else f"[red]Caro[/red] · {gap}"


def print_advice(item: advice.Advice) -> None:
    train, found = item.train, item.reference
    lines = [("Precio actual", price_text(train))]
    if found:
        lines += [("Mediana", euros(found.median_cents, train.estimated)),
                  ("Mínimo observado", euros(found.lowest_cents, train.estimated)),
                  ("Trenes distintos", str(found.trains)), ("Observaciones", str(found.observations))]
    out.print(f"\n[bold]Viaje {item.trip}, {planner.DIRECTION_WORDS[item.direction]}: {day_text(train.leaves.date())}, "
              f"{train_text(train)}[/bold]")
    for name, value in lines:
        out.print(f"{name:<20}{value:>12}")
    out.print(verdict_text(item))
    if not found:
        out.print(f"Hay {item.trains} trenes de {item.days} días. Hacen falta {advice.MIN_TRAINS} trenes de "
                  f"{advice.MIN_DAYS} días.")
        return
    words = {"lead": f"{history.lead(train.leaves.date(), advice.seen_at(train))} días de antelación",
             "weekday": WEEKDAYS[train.leaves.weekday()], "part": advice.part_of(train.leaves)}
    scope = ", ".join(words[k] for k in found.scope) or "todos los precios de la ruta"
    last = day_text(found.last_seen, year=True)
    period = f"el {last}" if found.first_seen == found.last_seen else f"del {day_text(found.first_seen, year=True)} al {last}"
    out.print(f"[dim]Comparo con {train.operator.capitalize()}: {scope}. Precios vistos {period}.[/dim]")


def advice_items(name: str, trip: int | None) -> tuple[Plan, list[advice.Advice]]:
    doc = store.load_plan(name)
    if trip:
        planner.trip_number(doc, trip)
    return doc, advice.for_plan(doc, trip)


def advice_data(name: str, trip: int | None = None) -> dict[str, Any]:
    doc, items = advice_items(name, trip)
    return {"plan": doc["name"], "advice": [item.to_dict() for item in items]}


def give_advice(name: PlanName, trip: OneTrip = None, as_json: Json = False) -> None:
    """Compara los precios de un plan con los que has visto antes."""
    if as_json:
        return emit(advice_data(name, trip))
    doc, items = advice_items(name, trip)
    if not items:
        raise UsageError(f"No hay trenes pendientes con precio. Ejecuta `trenes actualizar {doc['name']}`.")
    if trip:
        for item in items:
            print_advice(item)
    else:
        table = Table("#", "Tren", "Ahora", "Mediana", "Consejo", box=box.SIMPLE_HEAD, pad_edge=False, padding=(0, 1, 0, 0))
        for item in items:
            train, found = item.train, item.reference
            table.add_row(str(item.trip), f"{planner.DIRECTION_WORDS[item.direction]} {day_text(train.leaves.date())} "
                          f"{train.leaves:%H:%M} {label(train.operator)}", price_text(train),
                          euros(found.median_cents, train.estimated) if found else "-", verdict_text(item, short=True))
        out.print(table)
        if any(not item.reference for item in items):
            out.print(f"Hacen falta precios de {advice.MIN_TRAINS} trenes de {advice.MIN_DAYS} días, del mismo operador y sentido.")
            a, b = planner.stations(doc)
            both = " --ida-y-vuelta" if any(t["back"] for t in doc["trips"]) else ""
            who = f" --para {','.join(doc['people'])}" if doc["people"] else ""
            out.print(f"Guarda más precios con `trenes precios '{title_name(a.name)}' '{title_name(b.name)}' "
                      f"--mes {items[0].train.leaves:%Y-%m}{both}{who}`, con los mismos viajeros.")
        out.print(f"Detalle: `trenes aconsejar {doc['name']} --viaje {items[0].trip}`.")
    out.print("Es una comparación con los precios que has guardado. No predice si bajarán.")
    print_ages({o: [i.train.fetched_at for i in items if i.train.operator == o and i.train.fetched_at] for o in OPERATORS})
