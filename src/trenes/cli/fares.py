from datetime import date
from typing import Annotated, Optional

import typer
from rich import box
from rich.markup import escape
from rich.table import Table

from trenes.core import extras
from trenes.core.errors import UsageError
from trenes.core.models import Train, euros
from trenes.core.plans import Direction
from trenes.core.schedule import day_text
from trenes.planning import planner
from trenes.storage import store

from .common import PlanName, TripNumber, err, out, progress
from .display import label, train_text

Extras = Annotated[Optional[str], typer.Option(
    "--extras", help=f"Lo que necesitas, con comas: {', '.join(extras.LABELS)}. Varias maletas: maleta:2.")]


def names(codes) -> str:
    return ", ".join(extras.LABELS[code] for code in codes)


def additions(quote: extras.Quote, estimated: bool = False) -> str:
    return ", ".join(f"{p.offer.name.lower()}{f' ×{p.units}' if p.units > 1 else ''} {euros(p.cents, p.offer.approx)}"
                     for p in quote.paid) or "nada"


def print_quotes(train: Train, options: list[extras.Quote], wants: extras.Wants, adults: int) -> None:
    table = Table("#", "Tarifa", box=box.SIMPLE_HEAD, pad_edge=False, padding=(0, 1, 0, 0))
    table.add_column("Billete", justify="right", no_wrap=True)
    if wants:
        table.add_column("Añades")
        table.add_column("Total", justify="right", no_wrap=True)
    table.add_column("Ya incluye")
    for number, q in enumerate(options, 1):
        row = [str(number), escape(q.fare.name), euros(q.fare.total_cents, train.estimated)]
        if wants:
            text = additions(q) + (f". [red]No vende: {names(q.missing)}[/red]" if q.missing else "")
            row += [text, euros(q.total_cents, train.estimated or q.approx)]
        table.add_row(*row, names(extras.included(q.fare)) or ("-" if q.fare.extras is not None else "sin datos"),
                      style=None if number == 1 else "dim")
    out.print(table)
    for better in extras.upgrades(options, wants, adults):
        text = f"Por {euros(better.more_cents)} más, {better.quote.fare.name} añade: {names(better.perks)}."
        if better.saves > 0:
            text += f" Sueltos cuestan {euros(better.loose_cents)}."
        if better.unsold:
            text += f" {options[0].fare.name} no vende: {names(better.unsold)}."
        out.print(f"[green]{escape(text)}[/green]")
    if train.operator == "iryo" and extras.known(train):
        out.print("≈ Los extras de Iryo son precios de referencia. Compruébalos en su web.")


def print_prices(train: Train, adults: int) -> None:
    fare = train.cheapest
    if not fare or fare.extras is None:
        return
    rows = []
    for code in extras.LABELS:
        q = extras.quote(fare, {code: 1}, 1)
        if not q.missing:
            cents = q.total_cents - fare.total_cents
            rows.append(f"{code} ({euros(cents, q.approx) if cents else 'incluido'})")
    out.print(f"La tarifa más barata es {escape(fare.name)}. Extras, por unidad: {', '.join(rows)}.")


def show_fares(name: PlanName, trip: TripNumber, wanted: Extras = None) -> None:
    """Compara las tarifas de un viaje con los extras que necesitas."""
    wants = extras.parse(wanted)
    with store.lock():
        doc = store.load_plan(name)
    item = planner.trip_number(doc, trip)
    ways = planner.free_directions(item)
    if not ways:
        raise UsageError(f"El viaje {trip} ya está comprado o abierto.")
    found = planner.search_trips(doc, [({"out": item["out"], "back": item["back"]}, ways)], doc["operators"], progress)[0]
    for direction in ways:
        show_leg(doc, item, direction, [t for r in found[direction] for t in r.trains], wants)


def show_leg(doc, item, direction: Direction, trains: list[Train], wants: extras.Wants) -> None:
    adults = doc["adults"]
    trains = [t for t in trains if t.cheapest and not planner.rejection(doc, item, direction, t)]
    key = next((b["trains"][direction] for b in item["bookings"] if direction in b["trains"]), None)
    chosen = next((t for t in trains if t.key == key), None)
    title = f"{planner.DIRECTION_WORDS[direction].capitalize()}, {day_text(date.fromisoformat(item[direction]))}"
    if not chosen:
        out.print(f"[bold]{title}[/bold]: el tren del plan ya no está. Usa `trenes actualizar {doc['name']}`.")
    else:
        out.print(f"[bold]{title}: {train_text(chosen)}[/bold]")
        if extras.known(chosen):
            print_prices(chosen, adults)
            print_quotes(chosen, extras.quotes(chosen, wants, adults), wants, adults)
        else:
            err.print(f"{chosen.operator.capitalize()} no da los extras de este tren.")
    if not wants:
        return
    ranked = [(q, t) for t in trains if extras.known(t) for q in extras.quotes(t, wants, adults)[:1] if not q.missing]
    best: dict[str, tuple[extras.Quote, Train]] = {}
    for q, t in sorted(ranked, key=lambda row: (row[0].total_cents, row[1].minutes)):
        best.setdefault(t.operator, (q, t))
    if best:
        out.print("Lo más barato de cada operador con esos extras:")
        for q, t in best.values():
            out.print(f"  {label(t.operator)} {train_text(t)}: {escape(q.fare.name)}, "
                      f"{euros(q.total_cents, t.estimated or q.approx)}. Añades: {additions(q)}.")


def choose_fares(trains: dict[Direction, Train], adults: int, wants: extras.Wants | None,
                 ask) -> tuple[dict[Direction, extras.Quote], extras.Wants]:
    for direction, train in trains.items():
        if wants is None:
            out.print(f"[bold]{planner.DIRECTION_WORDS[direction].capitalize()}[/bold]")
            print_prices(train, adults)
    while wants is None:
        try:
            wants = extras.parse(ask("¿Qué necesitas? Escríbelo con comas, o pulsa Intro para lo más barato"))
        except UsageError as error:
            err.print(error.message)
    chosen = {}
    for direction, train in trains.items():
        options = extras.quotes(train, wants, adults)
        chosen[direction] = options[0]
        if not extras.known(train):
            continue
        out.print(f"[bold]{planner.DIRECTION_WORDS[direction].capitalize()}: {train_text(train)}[/bold]")
        print_quotes(train, options, wants, adults)
        answer = ask("Tarifa. Pulsa Intro para la 1, la más barata") or "1"
        while not answer.isdecimal() or not 1 <= int(answer) <= len(options):
            answer = ask(f"Escribe un número del 1 al {len(options)}") or "1"
        chosen[direction] = options[int(answer) - 1]
    return chosen, wants
