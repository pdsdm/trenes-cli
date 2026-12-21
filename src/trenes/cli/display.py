import time
from datetime import date, datetime

from rich import box
from rich.markup import escape
from rich.table import Table

from trenes import purchase
from trenes.core import discounts
from trenes.core.models import OPERATORS, Train, euros, known, travellers_text
from trenes.core.plans import Booking, Direction, Plan, Trip, kids_of
from trenes.core.schedule import MADRID, day_text, parse_day
from trenes.core.stations import normalise, short_name, title_name
from trenes.formatting import (
    STATE_WORDS,
    changes_text,
    duration,
    service_suffix,
    train_kind,
    train_times,
)
from trenes.planning import planner
from trenes.storage import cache

from .common import err, out

COLOURS = {"renfe": "magenta", "ouigo": "cyan", "iryo": "red"}
PRICE_WORDS = {"failed": "[red]fallo[/red]", "not_checked": "[dim]sin consultar[/dim]",
               "sold_out": "[yellow]sin plazas[/yellow]", "no_trains": "[dim]sin trenes[/dim]",
               "not_served": "[dim]no va[/dim]"}
STATE_COLOURS = {"paid": "green", "opened": "yellow", "unknown": "yellow", "failed": "red"}


def label(operator: str) -> str:
    return f"[{COLOURS[operator]}]{operator}[/]"


def kind_text(train: Train) -> str:
    return f"[{COLOURS[train.operator]}]{escape(train_kind(train))}[/]"


def service_text(train: Train) -> str:
    return kind_text(train) + service_suffix(train)


def price_text(train: Train) -> str:
    return euros(train.cents, train.estimated)


def booking_price(trip: Trip, booking: Booking) -> str:
    return euros(booking["total_cents"], planner.is_estimated(trip, booking))


def who_text(cards: list[str | None], children: int = 0, babies: int = 0) -> str:
    return ", ".join(filter(None, (travellers_text(len(cards), children, babies), discounts.summary(cards))))


def train_text(train: Train) -> str:
    changes = f" {changes_text(train)}" if train.changes else ""
    return f"{train_times(train)} {kind_text(train)}{changes}"


def best_marks(trains: list[Train]) -> tuple[str | None, str | None]:
    priced = [t for t in trains if t.cheapest]
    if len(priced) < 2:
        return None, None
    cheap = quick = None
    if len({t.cheapest.total_cents for t in priced if t.cheapest}) > 1:
        cheap = min(priced, key=lambda t: (t.cheapest.total_cents if t.cheapest else 0, t.minutes, t.leaves)).key
    if len({t.minutes for t in priced}) > 1:
        quick = min(priced, key=lambda t: (t.minutes, t.cheapest.total_cents if t.cheapest else 0, t.leaves)).key
    return cheap, quick


def print_trains(trains: list[Train], title: str, chosen: str | None = None, sort: str = "time") -> None:
    cheap, quick = best_marks(trains)
    ends = {"Desde": [short_name(t.origin) for t in trains], "Hasta": [short_name(t.destination) for t in trains]}
    varying = [k for k, values in ends.items() if len(set(values)) > 1]
    fixed = [f"{k.lower()} {values[0]}" for k, values in ends.items()
             if k not in varying and values and normalise(values[0]) not in normalise(title)]
    table = Table("Sale", "Llega", "Dura", "", "Tren", *varying, box=box.SIMPLE_HEAD, pad_edge=False, padding=(0, 1, 0, 0))
    table.add_column("Precio", justify="right", no_wrap=True)
    table.add_column("")
    for t in sorted(trains, key=lambda t: t.leaves if sort == "time" else
                    (t.cheapest is None, t.cheapest.total_cents if t.cheapest else 0, t.leaves)):
        marks = []
        if t.key == chosen:
            marks.append("[bold]elegido[/bold]")
        if t.key == cheap:
            marks.append("[green]más barato[/green]")
        if t.key == quick:
            marks.append("[blue]más rápido[/blue]")
        names = {"Desde": short_name(t.origin), "Hasta": short_name(t.destination)}
        table.add_row(f"{t.leaves:%H:%M}", f"{t.arrives:%H:%M}", duration(t), changes_text(t), service_text(t),
                      *(escape(names[k]) for k in varying),
                      price_text(t) if t.cheapest else "[dim]completo[/dim]", ", ".join(marks),
                      style=None if t.cheapest else "dim")
    out.print(f"[bold]{', '.join([title, *map(escape, fixed)])}[/bold]")
    out.print(table)


def moment_text(moment: datetime) -> str:
    moment = moment.astimezone(MADRID)
    day = "" if moment.date() == parse_day("hoy") else f"{day_text(moment.date())} "
    return f"{day}{moment:%H:%M}"


def print_ages(moments: dict[str, list[str]], cached: bool = False) -> None:
    ages = [f"{label(o)} {moment_text(min(map(datetime.fromisoformat, moments[o])))}" for o in OPERATORS if moments.get(o)]
    if ages:
        out.print(f"Precios consultados: {', '.join(ages)}."
                  + (" Son precios guardados. Añade --actualizar para consultar otra vez." if cached else ""))


def print_times(stats: cache.Stats, start: float) -> None:
    total = time.monotonic() - start
    err.print(f"Consultas: {stats.queries}. Copias usadas: {stats.copies}. Espera de los operadores: {stats.waited:.2f} s. "
              f"Tiempo local: {max(0, total - stats.waited):.2f} s.")


def plan_table(plan: Plan, round_trip: bool, with_state: bool, stacked: bool = False) -> Table:
    ways: tuple[Direction, ...] = ("out", "back") if round_trip else ("out",)
    heads = ["Ida y vuelta"] if stacked else [planner.DIRECTION_WORDS[d].capitalize() for d in ways]
    table = Table("#", box=box.SIMPLE_HEAD, pad_edge=False, padding=(0, 1, 0, 0))
    for head in heads:
        table.add_column(head, no_wrap=True, min_width=9)
        table.add_column("", min_width=11)
        table.add_column("", justify="right", no_wrap=True)
    table.add_column("Total", justify="right", no_wrap=True)
    if with_state:
        table.add_column("Estado", min_width=9)
    for trip in plan["trips"]:
        chosen = {d: planner.train_of(trip, d, key) for bk in trip["bookings"] for d, key in bk["trains"].items()}
        legs = []
        for d in ways:
            train = chosen.get(d) or planner.best_single(plan, trip, d)
            why = None if train else planner.problem(plan, trip, d)
            legs.append([day_text(date.fromisoformat(known(trip[d]))),
                         f"[red]{why}[/red]" if why else train_text(known(train)),
                         price_text(train) if train and train.cheapest else ""])
        guess = any(planner.is_estimated(trip, bk) for bk in trip["bookings"])
        end = [euros(planner.total(trip), guess) if planner.is_complete(trip) else "[red]pendiente[/red]"]
        if with_state:
            parts = [f"[{STATE_COLOURS.get(bk['state'], 'white')}]{STATE_WORDS[bk['state']]}[/]"
                     + (f" {escape(bk['locator'])}" if bk["locator"] else "") for bk in trip["bookings"]]
            end.append("saltado" if trip["skip"] else ", ".join(dict.fromkeys(parts)))
        style = "dim" if trip["skip"] else None
        if stacked:
            table.add_row(str(trip["n"]), *legs[0], *end, style=style)
            table.add_row("", *legs[1], style=style)
        else:
            table.add_row(str(trip["n"]), *(cell for leg in legs for cell in leg), *end, style=style)
    return table


def show_plan(plan: Plan) -> None:
    a, b = planner.stations(plan)
    cards = discounts.cards_of(plan)
    kids = kids_of(plan)
    who = (", ".join([*plan["people"], *plan.get("kid_people", []), *filter(None, [discounts.summary(cards)])])
           if plan["people"] else who_text(cards, *kids))
    limit = f", máximo {euros(plan['max_price_cents'])} por persona y trayecto" if plan["max_price_cents"] else ""
    limit += f", llegada hasta las {plan['arrive_by']}" if plan.get("arrive_by") else ""
    active = [t for t in plan["trips"] if not t["skip"]]
    with_state = any(bk["state"] != "planned" for t in active for bk in t["bookings"]) or len(active) < len(plan["trips"])
    round_trip = any(t["back"] for t in plan["trips"])
    out.print(f"[bold]{plan['name']}: {escape(title_name(a.name))} → {escape(title_name(b.name))}, {who}{limit}[/bold]")
    table = plan_table(plan, round_trip, with_state)
    if round_trip and out.measure(table, options=out.options.update(max_width=1000)).maximum > out.width:
        table = plan_table(plan, round_trip, with_state, stacked=True)
    out.print(table)
    amount = sum(planner.total(t) or 0 for t in active)
    payments = sum(len(t["bookings"]) for t in active)
    missing = sum(not planner.is_complete(t) for t in active)
    guess = any(planner.is_estimated(t, bk) for t in active for bk in t["bookings"])
    out.print(f"{'Subtotal' if missing else 'Total'} {euros(amount, guess)} para {travellers_text(plan['adults'], *kids_of(plan))}, en {payments} pago{'s' * (payments != 1)}."
              + (f" {missing} viaje{'s' * (missing != 1)} pendiente{'s' * (missing != 1)}." if missing else ""))
    if guess:
        out.print("≈ Precio calculado. El precio final está en la web.")
    moments: dict[str, list[str]] = {}
    for trip in active:
        for d in planner.free_directions(trip):
            for train in trip["trains"][d]:
                if train.get("fetched_at"):
                    moments.setdefault(train["operator"], []).append(train["fetched_at"])
    print_ages(moments)
    old = [str(t["n"]) for t in active for bk in t["bookings"] if bk["state"] == "planned" and purchase.age(t, bk)]
    if old:
        out.print(f"[yellow]Precio de Iryo antiguo en: {', '.join(dict.fromkeys(old))}. "
                  f"Actualízalo con `trenes actualizar {plan['name']}`.[/yellow]")
    unchecked = [t for t in active if any(planner.iryo_missing(t, d) for d in planner.free_directions(t))]
    if unchecked:
        out.print(f"Faltan precios de Iryo. Búscalos con `trenes actualizar {plan['name']} --completo`, "
                  f"o cópialos de su web con `trenes iryo {plan['name']}`.")
    for trip in active:
        for note in planner.gaps(trip):
            if "sin consultar" not in note:
                out.print(f"[yellow]Viaje {trip['n']}: {escape(note)}[/yellow]")


def hours(minutes: int) -> str:
    return f"{minutes // 60}h{minutes % 60:02d}"
