import copy
import json
import os
import select
import shutil
import sys
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich import box
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from . import (__version__, advice, cache, copies, discounts, flexible, history, ics, optimizer, planner, prices, profiles,
               purchase, quota, store, watch)
from .errors import TrenesError, UsageError
from .models import OPERATORS, Train, adults_text, euros, useful
from .operators import iryo as iryo_shop
from .operators import ouigo as ouigo_shop
from .operators import renfe as renfe_shop
from .schedule import (MADRID, MONTHS, WEEKDAYS, Rule, Window, day_text, expand, month_range, parse_day, parse_time,
                       parse_weekdays)
from .stations import Station, find, iryo_serves, normalise, resolve, short_name, title_name

app = typer.Typer(no_args_is_help=True, add_completion=False, rich_markup_mode=None, pretty_exceptions_enable=False,
                  help="Busca, planifica y compra trenes en España: Renfe, Ouigo e Iryo.")
people_app = typer.Typer(no_args_is_help=True, help="Viajeros guardados en este ordenador.")
app.add_typer(people_app, name="personas")
app.add_typer(people_app, name="people", hidden=True)
profiles_app = typer.Typer(no_args_is_help=True, help="Viajes que se repiten cada mes.")
app.add_typer(profiles_app, name="perfiles")
app.add_typer(profiles_app, name="profiles", hidden=True)
out = Console(highlight=False)
err = Console(stderr=True, highlight=False)

Json = Annotated[bool, typer.Option("--json", help="Escribe JSON.")]
For = Annotated[Optional[str], typer.Option("--para", "--for", help="Personas guardadas, separadas por comas.")]
Adults = Annotated[Optional[int], typer.Option("--adultos", "--adults", min=1, max=9, help="Número de adultos.")]
Discounts = Annotated[Optional[str], typer.Option(
    "--descuento", "--discount", help="familia-general, familia-especial, dorada o estudiante. Uno para todos, o uno por "
    "persona con comas (ninguno para quien no tiene).")]
Direct = Annotated[bool, typer.Option("--directo", "--direct", help="Solo trenes sin transbordo.")]
Operators = Annotated[Optional[str], typer.Option("--operadores", "--operators", help="renfe,ouigo,iryo")]
Fresh = Annotated[bool, typer.Option("--actualizar", "--fresh", help="Consulta otra vez, sin usar los precios "
                                     "guardados: 15 minutos, o 12 horas en Iryo.")]
CopyIryo = Annotated[bool, typer.Option("--iryo", help="Abre las páginas de Iryo para que las copies.")]
Complete = Annotated[bool, typer.Option("--completo", "--complete", help="Espera y sigue hasta tener todos los precios "
                                        "de Iryo. Un mes tarda alrededor de 1 hora.")]
Times = Annotated[bool, typer.Option("--tiempos", "--timing", help="Muestra el número de consultas y lo que tardan.")]
Origin = Annotated[str, typer.Argument(metavar="ORIGEN")]
Destination = Annotated[str, typer.Argument(metavar="DESTINO")]
PlanName = Annotated[str, typer.Argument(metavar="PLAN")]
TripNumber = Annotated[int, typer.Option("--viaje", "--trip", min=1, help="Número del viaje.")]
OneTrip = Annotated[Optional[int], typer.Option("--viaje", "--trip", min=1, help="Solo este viaje.")]
COLOURS = {"renfe": "magenta", "ouigo": "cyan", "iryo": "red"}
PRICE_WORDS = {"failed": "[red]fallo[/red]", "not_checked": "[dim]sin consultar[/dim]",
               "sold_out": "[yellow]sin plazas[/yellow]", "no_trains": "[dim]sin trenes[/dim]",
               "not_served": "[dim]no va[/dim]"}
STATE_COLOURS = {"paid": "green", "opened": "yellow", "unknown": "yellow", "failed": "red"}
STATE_WORDS = {"planned": "pendiente", "opened": "abierto", "paid": "pagado", "failed": "no pagado", "unknown": "dudoso"}
STATE_INPUT = {"pagado": "paid", "fallido": "failed", "dudoso": "unknown", "paid": "paid", "failed": "failed",
               "unknown": "unknown"}


def command(name: str, *aliases: str, group: typer.Typer = app):
    def register(function):
        group.command(name)(function)
        for alias in aliases:
            group.command(alias, hidden=True)(function)
        return function
    return register


def confirm(question: str) -> bool:
    while True:
        answer = normalise(typer.prompt(f"{question} [s/n]", default="n", show_default=False))
        if answer in ("s", "si", "y", "yes"):
            return True
        if answer in ("n", "no"):
            return False


def emit(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def party(people: str | None, adults: int | None, cards: str | None) -> tuple[list[str], list[str | None]]:
    ids = store.pick_people(people)
    if ids and adults is not None:
        raise UsageError("Usa --para o --adultos, no los dos.")
    if ids and cards is not None:
        raise UsageError("Cada persona guardada tiene su descuento. Cámbialo con `trenes personas añadir`.")
    if ids:
        saved = store.people()
        found = [saved[p].get("card") for p in ids]
    else:
        found = discounts.parse_list(cards, adults)[1]
    if len(found) > 9:
        raise UsageError("Una compra admite 9 viajeros como máximo.")
    return ids, found


def route(origin: str, destination: str):
    a, b = resolve(origin), resolve(destination)
    if a == b:
        raise UsageError("El origen y el destino son iguales.")
    return a, b


def operator_list(text: str | None) -> list[str]:
    if not text:
        return list(OPERATORS)
    chosen = [o.strip().lower() for o in text.split(",") if o.strip()]
    if not chosen or any(o not in OPERATORS for o in chosen):
        raise UsageError(f"Los operadores son {', '.join(OPERATORS)}.")
    return chosen


def progress(text: str) -> None:
    if err.is_terminal:
        err.print(f"[dim]consultado {text}[/dim]")


def label(operator: str) -> str:
    return f"[{COLOURS[operator]}]{operator}[/]"


def kind_text(train: Train) -> str:
    kinds = dict.fromkeys(k.strip().upper().removeprefix("AVE ") for k in train.kind.split("+"))
    return f"[{COLOURS[train.operator]}]{escape('+'.join(kinds))}[/]"


def service_text(train: Train) -> str:
    return kind_text(train) + ("" if train.operator == "iryo" else f" {train.service}")


def duration(train: Train) -> str:
    return f"{train.minutes // 60}h{train.minutes % 60:02d}"


def changes_text(train: Train) -> str:
    return f"{train.changes} transb." if train.changes else "directo"


def price_text(train: Train) -> str:
    return euros(train.cheapest.total_cents, train.estimated)


def booking_price(trip: dict, booking: dict) -> str:
    return euros(booking["total_cents"], planner.is_estimated(trip, booking))


def who_text(cards: list[str | None]) -> str:
    return ", ".join(filter(None, (adults_text(len(cards)), discounts.summary(cards))))


def train_text(train: Train) -> str:
    changes = f" {changes_text(train)}" if train.changes else ""
    return f"{train.leaves:%H:%M}-{train.arrives:%H:%M} {kind_text(train)}{changes}"


def print_trains(trains: list[Train], title: str, chosen: str | None = None, sort: str = "time") -> None:
    priced = [t for t in trains if t.cheapest]
    low = min((t.cheapest.total_cents for t in priced), default=None)
    quick = min((t.minutes for t in priced), default=None)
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
        if t.cheapest and t.cheapest.total_cents == low:
            marks.append("[green]más barato[/green]")
        if t.cheapest and t.minutes == quick:
            marks.append("[blue]más rápido[/blue]")
        names = {"Desde": short_name(t.origin), "Hasta": short_name(t.destination)}
        table.add_row(f"{t.leaves:%H:%M}", f"{t.arrives:%H:%M}", duration(t), changes_text(t), service_text(t),
                      *(escape(names[k]) for k in varying),
                      price_text(t) if t.cheapest else "[dim]completo[/dim]", ", ".join(marks),
                      style=None if t.cheapest else "dim")
    out.print(f"[bold]{', '.join([title, *map(escape, fixed)])}[/bold]")
    out.print(table)


@command("estaciones", "stations")
def stations(query: Annotated[str, typer.Argument(metavar="NOMBRE")], as_json: Json = False) -> None:
    """Busca una estación o su código."""
    hits = find(query)
    if as_json:
        return emit([s.to_dict() for s in hits])
    if not hits:
        resolve(query)
    table = Table("Código", "Estación", "Operadores")
    for s in hits:
        table.add_row(s.code, escape(s.name), " ".join(label(o) for o in OPERATORS if s.code_for(o)))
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


def wait_for_iryo(left: int) -> bool:
    try:
        with err.status("") as status:
            while free := quota.free_at():
                status.update(f"Iryo: faltan {left} consultas. Sigo a las {moment_text(free + timedelta(minutes=1))}. "
                              "Ctrl+C para parar.")
                time.sleep(min(10, max(1, (free - cache.now()).total_seconds())))
    except KeyboardInterrupt:
        err.print("He parado. Los precios consultados están guardados.")
        return False
    return True


def fill_iryo(missing: Callable[[], int], ask: Callable[[], None]) -> None:
    left, stuck = missing(), 0
    while left and stuck < 2 and wait_for_iryo(left):
        ask()
        now = missing()
        left, stuck = now, 0 if now < left else stuck + 1


def complete_plan(name: str) -> dict:
    def ask() -> None:
        with store.lock():
            doc = store.load_plan(name)
            planner.refresh(doc, list(filter(planner.needs_iryo, doc["trips"])), progress, False, operators=["iryo"])
            planner.save(doc)
            remember(doc)

    if "iryo" in store.load_plan(name)["operators"]:
        fill_iryo(lambda: sum(map(planner.needs_iryo, store.load_plan(name)["trips"])), ask)
    return store.load_plan(name)


@command("buscar", "search")
def search(origin: Origin, destination: Destination,
           day: Annotated[Optional[str], typer.Option("--fecha", "--date", "-d",
                                                      help="2027-02-05, 5/2, viernes, hoy o mañana.")] = None,
           back: Annotated[Optional[str], typer.Option("--vuelta", "--return", "-r", help="Fecha de vuelta.")] = None,
           after: Annotated[str, typer.Option("--desde", "--after", help="Primera salida, HH:MM.")] = "00:00",
           before: Annotated[str, typer.Option("--hasta", "--before", help="Última salida, HH:MM.")] = "23:59",
           people: For = None, adults: Adults = None, cards: Discounts = None, operators: Operators = None,
           sort: Annotated[str, typer.Option("--orden", "--sort", help="hora o precio")] = "hora",
           direct: Direct = False,
           everything: Annotated[bool, typer.Option("--todo", "--all", help="También las conexiones peores.")] = False,
           open_page: Annotated[Optional[str], typer.Option("--abrir", "--open", help="Abre la web de un operador.")] = None,
           copy_iryo: CopyIryo = False, fresh: Fresh = False, times: Times = False, as_json: Json = False) -> None:
    """Busca una fecha, o una ida y vuelta."""
    if not day:
        raise UsageError("Falta la fecha. Por ejemplo: -d viernes")
    a, b = route(origin, destination)
    first, last = parse_day(day), parse_day(back) if back else None
    if first < parse_day("hoy"):
        raise UsageError(f"La fecha {day_text(first, True)} ya ha pasado.")
    if last and last < first:
        raise UsageError("La vuelta es anterior a la ida.")
    _, travellers = party(people, adults, cards)
    count = len(travellers)
    sort = {"hora": "time", "precio": "price"}.get(sort, sort)
    if sort not in ("time", "price"):
        raise UsageError("El orden es hora o precio.")
    if open_page and open_page not in OPERATORS:
        raise UsageError(f"Los operadores son {', '.join(OPERATORS)}.")
    window = Window(parse_time(after), parse_time(before))
    if window.start > window.end:
        raise UsageError("La hora de --desde es posterior a la de --hasta.")
    request = planner.Request(a, b, first, last, window, window, travellers)
    asked = operator_list(operators)
    if copy_iryo:
        asked = need_iryo_copies("buscar --iryo", asked, as_json)
        copy_iryo_days([(a, b), (b, a)], [[first], [last] if last else []], fresh)
    stats, start = cache.Stats(), time.monotonic()
    found = planner.search([request], asked, progress, fresh, stats)[0]
    if times:
        print_times(stats, start)
    if direct:
        for r in [r for results in found.values() for r in results]:
            r.trains = [t for t in r.trains if not t.changes]
    if as_json:
        emit({"origin": a.to_dict(), "destination": b.to_dict(), "adults": count, "cards": travellers,
              "out": [r.to_dict() for r in found["out"]], "back": [r.to_dict() for r in found["back"]]})
    for direction, when in (("out", first), ("back", last)):
        if as_json or not when:
            continue
        x, y = (a, b) if direction == "out" else (b, a)
        trains = [t for r in found[direction] for t in r.trains]
        shown = trains if everything else useful(trains)
        title = f"{escape(title_name(x.name))} → {escape(title_name(y.name))}, {day_text(when, True)}, {who_text(travellers)}"
        if shown:
            print_trains(shown, title, sort=sort)
        elif any(r.status in ("ok", "no_trains") for r in found[direction]):
            out.print(f"[bold]{title}[/bold]: no hay trenes.")
        else:
            out.print(f"[bold]{title}[/bold]: sin resultados.")
        if len(shown) < len(trains):
            out.print(f"[dim]Con --todo se ven {len(trains) - len(shown)} más: conexiones peores.[/dim]")
        if any(t.estimated for t in shown):
            out.print("[dim]≈ Precio calculado. El precio final está en la web.[/dim]")
        if discounts.is_abroad(a, b) and any(c in discounts.FAMILY for c in travellers):
            out.print("[dim]Renfe no da el descuento de familia numerosa entre España y Francia.[/dim]")
        for r in found[direction]:
            if r.status == "not_checked":
                out.print(f"{label(r.operator)}: {escape(r.message or 'sin consultar.')}")
            elif r.status not in ("ok", "not_served", "not_checked", "no_trains"):
                out.print(f"{label(r.operator)}: {escape(r.message or r.status)}")
            elif r.message and r.status != "not_served":
                out.print(f"[dim]{escape(r.message)}[/dim]")
    if not as_json:
        answers = [r for results in found.values() for r in results if r.fetched_at]
        print_ages({o: [r.fetched_at for r in answers if r.operator == o] for o in OPERATORS},
                   any(r.cached for r in answers))
    if open_page:
        open_search(open_page, a, b, first, last, travellers)
    results = [r for d in found.values() for r in d if r.status not in ("not_checked", "not_served")]
    if results and all(r.status not in ("ok", "no_trains") for r in results):
        raise typer.Exit(5)


def month_grid(rows: list[prices.DayPrice]) -> Table:
    table = Table(*WEEKDAYS, box=box.SIMPLE_HEAD, pad_edge=False, padding=0)
    for column in table.columns:
        column.justify, column.min_width = "right", 10
    best = prices.cheapest(rows)
    cells = {}
    for row in rows:
        text = PRICE_WORDS.get(row.status, "")
        if row.best:
            text = euros(row.best.total_cents, row.best.train.estimated)
            text = f"[bold green]{text}[/]" if row in best else text
        cells[row.day] = f"[dim]{row.day.day}[/dim]\n{text}"
    monday = rows[0].day - timedelta(days=rows[0].day.weekday())
    while monday <= rows[-1].day:
        table.add_row(*(cells.get(monday + timedelta(days=n), "") for n in range(7)))
        monday += timedelta(days=7)
    return table


def month_detail(rows: list[prices.DayPrice]) -> Table:
    table = Table("Día", *(label(o) for o in OPERATORS), box=box.SIMPLE_HEAD, pad_edge=False, padding=(0, 2, 0, 0))
    best = prices.cheapest(rows)
    for row in rows:
        cells = []
        for quote in row.quotes:
            text = PRICE_WORDS.get(quote.status, "")
            if quote.train:
                price = price_text(quote.train)
                low = row in best and quote.total_cents == row.best.total_cents
                text = f"{f'[bold green]{price}[/]' if low else price} {quote.train.leaves:%H:%M}"
            cells.append(text)
        table.add_row(day_text(row.day), *cells)
    return table


def print_month(rows: list[prices.DayPrice], title: str, asked: list[str], detail: bool) -> None:
    out.print(f"[bold]{title}[/bold]")
    out.print(month_detail(rows) if detail else month_grid(rows))
    best = prices.cheapest(rows)
    if best:
        names = ", ".join(day_text(r.day) for r in best) if len(best) <= 5 else f"{len(best)} días en verde"
        out.print(f"Más barato: {names}, {price_text(best[0].best.train)}.")
    for operator in asked:
        quotes = [(r.day, r.quote(operator)) for r in rows]
        failed = [(d, q) for d, q in quotes if q.status == "failed"]
        if failed:
            days = ", ".join(day_text(d) for d, _ in failed)
            reasons = " ".join(dict.fromkeys(q.message or "Consulta fallida." for _, q in failed))
            out.print(f"{label(operator)}: ha fallado {days}. {escape(reasons)}")
        stopped = [d for d, q in quotes if q.status == "not_checked" and q.message]
        why = dict.fromkeys(q.message for _, q in quotes if q.status == "not_checked" and q.message)
        if stopped:
            out.print(f"{label(operator)}: he parado. Quedan {len(stopped)} día{'s' * (len(stopped) != 1)} sin consultar."
                      + "".join(f" {escape(m)}" for m in why))
    missing = [o for o in OPERATORS if any(r.quote(o).status == "not_checked" and not r.quote(o).message for r in rows)]
    if missing:
        names = [label(o) + (f" ({days} días)" if (days := sum(r.quote(o).status == "not_checked" for r in rows)) < len(rows)
                             else "") for o in missing]
        out.print(f"Sin consultar: {', '.join(names)}. Pueden tener precios más bajos.")


def copy_iryo_days(ways: list[tuple[Station, Station]], days: list[list[date]], fresh: bool) -> None:
    pages = [IryoPage(None, direction, x, y, day)
             for direction, (x, y), wanted in zip(planner.DIRECTIONS, ways, days) for day in wanted
             if iryo_serves(x, y) and (fresh or not copies.find(x, y, day, Window(), [None]))]
    read_iryo_groups(pages, 8, 1, lambda page, trains: copies.save(page.origin, page.destination, page.day, trains))


def need_iryo_copies(command: str, operators: list[str], as_json: bool) -> list[str]:
    if as_json:
        raise UsageError("Usa --iryo o --json, no los dos. Las copias de Iryo valen 12 horas también para --json.")
    need_terminal(command)
    return [o for o in OPERATORS if o in operators or o == "iryo"]


@command("precios", "prices")
def month_view(origin: Origin, destination: Destination,
               month: Annotated[Optional[str], typer.Option("--mes", "--month", help="febrero o 2027-02")] = None,
               weekdays: Annotated[Optional[str], typer.Option("--dias", "--days",
                                                               help="Solo esos días de la semana: viernes,domingo.")] = None,
               window: Annotated[str, typer.Option("--franja", "--window",
                                                   help="16:00-21:00, mañana, tarde, noche o cualquiera.")] = "cualquiera",
               both: Annotated[bool, typer.Option("--ida-y-vuelta", "--round-trip",
                                                  help="También los precios del sentido contrario.")] = False,
               detail: Annotated[bool, typer.Option("--detalle", "--detail",
                                                    help="Una línea por día, con cada operador.")] = False,
               people: For = None, adults: Adults = None, cards: Discounts = None, direct: Direct = False,
               operators: Operators = None,
               copy_iryo: CopyIryo = False, complete: Complete = False,
               fresh: Fresh = False, times: Times = False, as_json: Json = False) -> None:
    """Muestra el precio más bajo de cada día de un mes."""
    if not month:
        raise UsageError("Falta el mes. Por ejemplo: --mes febrero")
    a, b = route(origin, destination)
    chosen = parse_weekdays(weekdays) if weekdays is not None else None
    days, hours_wanted = prices.days_of(month, chosen), Window.parse(window)
    _, travellers = party(people, adults, cards)
    asked = operator_list(operators)
    if copy_iryo:
        asked = need_iryo_copies("precios --iryo", asked, as_json)
    ways = [(a, b), (b, a)] if both else [(a, b)]
    if copy_iryo:
        copy_iryo_days(ways, [days] * len(ways), fresh)
    def keep(trains: list[tuple[str, str, Train]]) -> None:
        save_history(lambda: history.record(trains, len(travellers), travellers))

    stats, start = cache.Stats(), time.monotonic()
    amount = len(days) * len(ways) * len(asked)
    count = 0
    found = []
    with err.status(f"Consultando 0 de {amount}") as status:
        def advance(_: str) -> None:
            nonlocal count
            count += 1
            status.update(f"Consultando {count} de {amount}")

        for x, y in ways:
            found.append(prices.month_prices(x, y, days, hours_wanted, travellers, asked, direct, advance, fresh, stats,
                                             keep))
    if complete and "iryo" in asked:
        def ask_iryo() -> None:
            for n, (x, y) in enumerate(ways):
                if late := [r.day for r in prices.needs_iryo(found[n])]:
                    found[n] = prices.replace_iryo(found[n], prices.month_prices(
                        x, y, late, hours_wanted, travellers, ["iryo"], direct, progress, False, stats, keep))

        fill_iryo(lambda: sum(len(prices.needs_iryo(rows)) for rows in found), ask_iryo)
    if times:
        print_times(stats, start)
    quotes = [q for rows in found for r in rows for q in r.quotes]
    if as_json:
        emit({"origin": a.to_dict(), "destination": b.to_dict(), "adults": len(travellers), "cards": travellers,
              "month": f"{days[0]:%Y-%m}", "weekdays": chosen, "window": str(hours_wanted), "direct": direct,
              "out": [r.to_dict() for r in found[0]], "back": [r.to_dict() for r in found[1]] if both else []})
    else:
        hours_text = "" if hours_wanted == Window() else f", {hours_wanted}"
        for (x, y), rows in zip(ways, found):
            print_month(rows, f"{escape(title_name(x.name))} → {escape(title_name(y.name))}, {MONTHS[days[0].month - 1]} "
                              f"{days[0].year}{hours_text}, {who_text(travellers)}", asked, detail)
        if any(q.train and q.train.estimated for q in quotes):
            out.print("[dim]≈ Precio calculado. El precio final está en la web.[/dim]")
        answers = [q for q in quotes if q.fetched_at]
        print_ages({o: [q.fetched_at for q in answers if q.operator == o] for o in OPERATORS},
                   any(q.cached for q in answers))
    answered = [q for q in quotes if q.status not in ("not_checked", "not_served")]
    if answered and all(q.status == "failed" for q in answered):
        raise typer.Exit(5)


def open_search(operator: str, a, b, day: date, back: date | None, cards: list[str | None]) -> None:
    if not a.code_for(operator) or not b.code_for(operator):
        raise UsageError(f"{operator} no hace esta ruta.")
    steps = []
    if operator == "iryo":
        urls = [iryo_shop.link(a, b, day, len(cards))] + ([iryo_shop.link(b, a, back, len(cards))] if back else [])
    elif operator == "ouigo":
        urls = [ouigo_shop.link(a, b, day, back, [{"card": c} for c in cards])]
    else:
        links = ([renfe_shop.link(a, b, day), renfe_shop.link(b, a, back)]
                 if back and not renfe_shop.same_shop(day, back) else [renfe_shop.link(a, b, day, back)])
        urls = [url for url, _ in links]
        steps = [*links[0][1], *([f"Pon {len(cards)} personas."] if len(cards) > 1 else [])]
    if steps:
        err.print(f"En la web de Renfe: {' '.join(steps)}")
    for url in urls:
        webbrowser.open(url)


def remember(plan: dict) -> None:
    save_history(lambda: history.record_plan(plan))


def save_history(save: Callable[[], int]) -> None:
    try:
        save()
    except TrenesError as error:
        err.print(f"[yellow]No he guardado el historial: {escape(error.message)}[/yellow]")


def plan_table(plan: dict, round_trip: bool, with_state: bool, stacked: bool = False) -> Table:
    ways = ("out", "back") if round_trip else ("out",)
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
            legs.append([day_text(date.fromisoformat(trip[d])), f"[red]{why}[/red]" if why else train_text(train),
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


def show_plan(plan: dict) -> None:
    a, b = planner.stations(plan)
    cards = planner.cards_of(plan)
    who = ", ".join([*plan["people"], *filter(None, [discounts.summary(cards)])]) if plan["people"] else who_text(cards)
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
    out.print(f"{'Subtotal' if missing else 'Total'} {euros(amount, guess)} para {adults_text(plan['adults'])}, en {payments} pago{'s' * (payments != 1)}."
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


def create_plan(origin: str, destination: str, outbound: str | None, inbound: str | None, month: str | None,
                start: str | None, end: str | None, people: str | None, adults: int | None, cards: str | None,
                max_price: float | None, prefer: str, arrive: str | None, direct: bool, operators: str | None,
                name: str | None, replace: bool, fresh: bool, times: bool,
                planned: Callable[[date], str | None] = lambda day: None, **extra: object) -> dict:
    if not outbound:
        raise UsageError("Falta la ida. Por ejemplo: --ida viernes@tarde")
    if bool(month) == bool(start and end):
        raise UsageError("Usa --mes, o --desde y --hasta juntos.")
    first, last = month_range(month) if month else (parse_day(start), parse_day(end))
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
    ids, travellers = party(people, adults, cards)
    title = store.check_name(name or f"{a.code}-{b.code}-{first:%Y-%m}".replace(" ", ""))
    with store.lock():
        if saved := store.existing_plan(title):
            if not replace:
                raise UsageError(f"El plan {saved!r} ya existe. Usa --reemplazar u otro --nombre.")
            if any(planner.is_locked(t) for t in store.load_plan(saved)["trips"]):
                raise UsageError(f"El plan {saved!r} tiene compras abiertas o pagadas. Usa otro --nombre.")
            title = saved
        doc = planner.new_plan(title, a, b, go, ret, days, ids, travellers, max_price, prefer, operator_list(operators),
                               direct)
        doc.update(extra)
        doc["arrive_by"] = f"{parse_time(arrive):%H:%M}" if arrive else None
        stats, begun = cache.Stats(), time.monotonic()
        planner.refresh(doc, doc["trips"], progress, fresh, stats)
        planner.save(doc)
        remember(doc)
    if times:
        print_times(stats, begun)
    return doc


@app.command()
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
         complete: Complete = False, fresh: Fresh = False, times: Times = False, as_json: Json = False) -> None:
    """Planifica el mismo viaje en muchas fechas."""
    doc = create_plan(origin, destination, outbound, inbound, month, start, end, people, adults, cards, max_price, prefer,
                      arrive, direct, operators, name, replace, fresh, times)
    if complete:
        doc = complete_plan(doc["name"])
    emit(doc) if as_json else show_plan(doc)


@command("planes", "plans")
def plans(as_json: Json = False) -> None:
    """Lista los planes guardados."""
    if as_json:
        return emit(store.plan_names())
    if not store.plan_names():
        print("No hay planes. Crea uno con `trenes plan`.")
    for item in store.plan_names():
        print(item)


@command("ver", "show")
def show(name: PlanName, trip: OneTrip = None,
         as_json: Json = False) -> None:
    """Muestra un plan, o todos los trenes de un viaje."""
    doc = store.load_plan(name)
    if as_json:
        return emit(planner.trip_number(doc, trip) if trip else doc)
    if not trip:
        return show_plan(doc)
    item = planner.trip_number(doc, trip)
    for direction in planner.directions(item):
        trains = useful([Train.from_dict(t) for t in item["trains"][direction]])
        chosen = next((bk["trains"][direction] for bk in item["bookings"] if direction in bk["trains"]), None)
        print_trains(trains, f"Viaje {trip}, {planner.DIRECTION_WORDS[direction]}, {day_text(date.fromisoformat(item[direction]), True)}", chosen)
    out.print(f"Cambia un tren con `trenes editar {name} --viaje {trip} --ida renfe:18:27`.")


@command("editar", "edit")
def edit(name: PlanName, trip: TripNumber,
         skip: Annotated[Optional[bool], typer.Option("--saltar/--mantener", "--skip/--keep",
                                                      help="Quita o recupera el viaje.")] = None,
         outbound: Annotated[Optional[str], typer.Option("--ida", "--out", help="renfe:18:27, o auto")] = None,
         inbound: Annotated[Optional[str], typer.Option("--vuelta", "--back", help="ouigo:20:28, o auto")] = None,
         no_limit: Annotated[bool, typer.Option("--sin-maximo", help="Acepta un tren que supera el máximo.")] = False,
         as_json: Json = False) -> None:
    """Salta un viaje o elige otro tren."""
    with store.lock():
        doc = store.load_plan(name)
        item = planner.trip_number(doc, trip)
        if skip and planner.is_locked(item):
            raise UsageError(f"El viaje {trip} tiene una compra abierta o pagada. No se puede saltar.")
        if skip is not None:
            item["skip"] = skip
        for direction, service in (("out", outbound), ("back", inbound)):
            if service:
                if direction == "back" and not item["back"]:
                    raise UsageError("Este viaje no tiene vuelta.")
                planner.pin(doc, item, direction, service, no_limit)
        planner.choose(doc, item)
        planner.save(doc)
    emit(doc) if as_json else show_plan(doc)


@command("actualizar", "refresh")
def refresh(name: PlanName, complete: Complete = False, as_json: Json = False) -> None:
    """Busca otra vez los viajes sin comprar."""
    with store.lock():
        doc = store.load_plan(name)
        planner.refresh(doc, [t for t in doc["trips"] if not t["skip"]], progress)
        planner.save(doc)
        remember(doc)
    if complete:
        doc = complete_plan(doc["name"])
    emit(doc) if as_json else show_plan(doc)


def need_terminal(command: str) -> None:
    if not sys.stdin.isatty():
        raise UsageError(f"`trenes {command}` necesita una terminal, porque hace preguntas.")


def clipboard() -> str:
    try:
        return iryo_shop.read_clipboard()
    except UsageError:
        return ""


def pasted() -> str:
    import termios

    chunks = []
    while select.select([sys.stdin], [], [], 0.4)[0]:
        chunk = os.read(sys.stdin.fileno(), 65536)
        if not chunk:
            break
        chunks.append(chunk)
    termios.tcflush(sys.stdin, termios.TCIFLUSH)
    return b"".join(chunks).decode("utf-8", "replace") if chunks else "t"


def iryo_answer(seen: str) -> tuple[str, str]:
    if not sys.stdin.isatty():
        text = typer.prompt("Intro para leer lo copiado", default="", show_default=False).strip() or clipboard()
        return text, clipboard()
    while True:
        if select.select([sys.stdin], [], [], 0.25)[0]:
            return pasted().strip() or clipboard(), clipboard()
        text = clipboard()
        if text.strip() and text != seen:
            return text, text


@dataclass(frozen=True)
class IryoPage:
    trip: int | None
    direction: str
    origin: Station
    destination: Station
    day: date

    @property
    def title(self) -> str:
        trip = f"viaje {self.trip}, " if self.trip else ""
        return f"{trip}{planner.DIRECTION_WORDS[self.direction]} {day_text(self.day)}"

    def problem(self, text: str) -> str | None:
        return iryo_shop.page_problem(text, self.origin, self.destination, self.day)


def iryo_pages(doc: dict, trip: int | None, only_above: float | None, again: bool) -> list[IryoPage]:
    a, b = planner.stations(doc)
    pages = []
    for item in [planner.trip_number(doc, trip)] if trip else doc["trips"]:
        amount = planner.total(item)
        if item["skip"] or only_above is not None and amount is not None and amount <= only_above * 100:
            continue
        for direction in planner.free_directions(item):
            status = item["checks"][direction].get("iryo", {}).get("status")
            if status == "not_served" or (status in planner.ANSWERED and not again):
                continue
            x, y = (a, b) if direction == "out" else (b, a)
            pages.append(IryoPage(item["n"], direction, x, y, parse_day(item[direction])))
    return pages


def copied_page(text: str, pending: list[IryoPage], done: list[IryoPage]) -> IryoPage | str:
    if not iryo_shop.parse_text(text, pending[0].origin, pending[0].destination, pending[0].day, 1):
        return "No veo trenes en lo que has copiado."
    page = next((p for p in pending if not p.problem(text)), None)
    if page and (iryo_shop.page_dates(text) or confirm(f"No veo la fecha en el texto. ¿Es el {page.title}?")):
        return page
    if page:
        return "No he guardado esa copia."
    if any(not p.problem(text) for p in done):
        return "Ya he leído esa página."
    problems = {p.problem(text) for p in pending}
    return problems.pop() if len(problems) == 1 else "Esa página no es de ninguna búsqueda pendiente."


def read_iryo_pages(pages: list[IryoPage], adults: int, save: Callable[[IryoPage, list[Train]], None]) -> bool:
    pending, done = list(pages), []
    out.print("Copia cada página entera (Cmd+A, Cmd+C)" + (", en cualquier orden" if len(pages) > 1 else "")
              + ". La leo sola, sin volver aquí. También puedes pegarla aquí.")
    out.print(f"[dim]m + Intro: a mano{' la primera pendiente' if len(pages) > 1 else ''}. "
              "s + Intro: saltarla. t + Intro: terminar.[/dim]")
    seen = clipboard()
    for page in pages:
        url = iryo_shop.link(page.origin, page.destination, page.day)
        if not webbrowser.open(url):
            print(url)
    while pending:
        text, seen = iryo_answer(seen)
        order = text.lower()
        if order in ("t", "q"):
            return False
        page = pending[0] if order in ("m", "s") else copied_page(text, pending, done)
        if isinstance(page, str):
            out.print(f"[yellow]{page}[/yellow] Espero otra copia.")
            continue
        if order == "m":
            out.print(f"{page.title.capitalize()}:")
            trains = ask_iryo_train(page.origin, page.destination, page.day, adults)
            if trains is None:
                return False
        else:
            trains = [] if order == "s" else iryo_shop.parse_text(text, page.origin, page.destination, page.day, adults)
        if trains:
            save(page, trains)
            low = min(t.cheapest.total_cents for t in trains) // adults
            out.print(f"[green]{page.title.capitalize()}: {len(trains)} tren{'es' * (len(trains) != 1)}[/green], "
                      f"desde {euros(low)} por persona.")
        pending.remove(page)
        done.append(page)
        if pending:
            names = f": {'; '.join(p.title for p in pending)}" if len(pending) <= 3 else ""
            out.print(f"[dim]Falta{'n' * (len(pending) != 1)} {len(pending)}{names}.[/dim]")
    return True


def read_iryo_groups(pages: list[IryoPage], at_once: int, adults: int,
                     save: Callable[[IryoPage, list[Train]], None]) -> None:
    for start in range(0, len(pages), at_once):
        group = pages[start:start + at_once]
        out.print(f"\nIryo: abro {len(group)} página{'s' * (len(group) != 1)}"
                  + (f" ({start + 1}-{start + len(group)} de {len(pages)})" if len(pages) > len(group) else "")
                  + f": {'; '.join(p.title for p in group)}.")
        if not read_iryo_pages(group, adults, save):
            break


def ask_iryo_train(a, b, day: date, adults: int) -> list[Train] | None:
    trains = []
    while True:
        text = typer.prompt("Tren, por ejemplo 16:30-19:15 45,50 (vacío para seguir, t para terminar)", default="", show_default=False).strip()
        if not text:
            return trains
        if text.lower() in ("t", "q"):
            return trains or None
        try:
            times, price = text.split()
            leaves, arrives = map(parse_time, times.split("-"))
            cents = round(float(price.replace(",", ".")) * 100)
            if not 0 < cents < 100000:
                raise ValueError
            trains.append(iryo_shop.make_train(a, b, day, leaves, arrives, cents, adults))
        except (ValueError, UsageError):
            err.print("Escribe las horas, un espacio y el precio de una persona.")


@app.command()
def iryo(name: PlanName, trip: OneTrip = None,
         only_above: Annotated[Optional[float], typer.Option("--mas-de", "--only-above",
                                                             help="Solo viajes con un total mayor.")] = None,
         again: Annotated[bool, typer.Option("--otra-vez", "--again", help="También viajes con precio de Iryo.")] = False,
         at_once: Annotated[int, typer.Option("--a-la-vez", "--at-once", min=1, max=10,
                                              help="Páginas abiertas al mismo tiempo.")] = 8) -> None:
    """Añade los precios de Iryo que copias de su web."""
    need_terminal("iryo")
    with store.lock():
        doc = store.load_plan(name)
        if "iryo" not in doc["operators"]:
            raise UsageError("Este plan no incluye Iryo.")

        def save(page: IryoPage, trains: list[Train]) -> None:
            copies.save(page.origin, page.destination, page.day, trains, doc["adults"])
            planner.set_iryo(doc, planner.trip_number(doc, page.trip), page.direction, trains)
            planner.save(doc)
            remember(doc)

        read_iryo_groups(iryo_pages(doc, trip, only_above, again), at_once, doc["adults"], save)
        show_plan(doc)


@command("comprar", "buy")
def buy(name: PlanName, trip: OneTrip = None,
        yes: Annotated[bool, typer.Option("--si", "--yes", help="Aprueba el plan sin preguntar.")] = False,
        no_wait: Annotated[bool, typer.Option("--sin-esperar", "--no-wait", help="Abre una compra y termina.")] = False,
        dry_run: Annotated[bool, typer.Option("--enlaces", "--dry-run", help="Escribe los enlaces. No abre nada.")] = False,
        ) -> None:
    """Abre cada compra lista para que pagues."""
    if not dry_run and not (yes and no_wait):
        need_terminal("comprar")
    with store.lock():
        doc = store.load_plan(name)
        items = [t for t in ([planner.trip_number(doc, trip)] if trip else doc["trips"]) if not t["skip"]]
        stuck = [t["n"] for t in items for bk in t["bookings"] if bk["state"] in ("opened", "unknown")]
        today = parse_day("today")
        work = [(t, bk) for t in items for bk in t["bookings"]
                if bk["state"] in ("planned", "failed") and t["n"] not in stuck
                and parse_day(t[next(iter(bk["trains"]))]) >= today]
        if dry_run:
            for item, booking in work:
                url, steps = purchase.link(doc, item, booking, with_names=False)
                out.print(f"Viaje {item['n']} {label(booking['operator'])} {booking_price(item, booking)}. {' '.join(steps)}")
                print(url)
            return
        if stuck:
            err.print(f"Comprueba antes estos viajes: {', '.join(map(str, stuck))}. "
                      f"Usa `trenes marcar {name} --viaje N --estado pagado|fallido`.")
        if not work:
            raise UsageError("No hay compras para abrir.")
        if planner.saved_cards(doc) != planner.cards_of(doc):
            raise UsageError(f"Ha cambiado el descuento de una persona. Ejecuta `trenes actualizar {name}`.")
        show_plan(doc)
        amount = sum(bk["total_cents"] for _, bk in work)
        guess = any(planner.is_estimated(t, bk) for t, bk in work)
        if not yes and not confirm(
                f"¿Abrir {len(work)} compra{'s' * (len(work) != 1)} por {euros(amount, guess)}? Pagas en cada web"):
            return
        for item in dict((t["n"], t) for t, _ in work).values():
            buy_trip(doc, item, [bk for t, bk in work if t is item], no_wait)
            if no_wait:
                return
        show_plan(doc)


def buy_trip(doc: dict, item: dict, bookings: list[dict], no_wait: bool) -> None:
    advice = f"Ejecuta `trenes actualizar {doc['name']}`."
    for booking in bookings if len(bookings) > 1 else []:
        if problem := purchase.check(doc, item, booking).problem:
            text = f"Viaje {item['n']}, {booking['operator']}: {problem}. No abro ninguna compra de este viaje. {advice}"
            if no_wait:
                raise UsageError(text)
            err.print(escape(text))
            return
    for index, booking in enumerate(bookings):
        state = run_booking(doc, item, booking, no_wait, advice)
        if no_wait or state == "unknown":
            return
        if state != "paid" and index + 1 < len(bookings) and not confirm(
                f"Viaje {item['n']}: falta una parte. ¿Abrir la otra compra de este viaje?"):
            return


def run_booking(doc: dict, item: dict, booking: dict, no_wait: bool, advice: str) -> str:
    title = f"Viaje {item['n']}, {booking['operator']}"
    approved = booking["total_cents"]
    checked = purchase.check(doc, item, booking)
    problem, now = checked.problem, checked.total_cents
    if not problem and now > approved and (no_wait or not confirm(
            f"{title}: el precio ha pasado de {euros(approved)} a {euros(now)}. ¿Continuar?")):
        problem = f"el precio ha pasado de {euros(approved)} a {euros(now)}"
    if not problem and checked.warning and (no_wait or not confirm(f"{title}: {checked.warning}. ¿Continuar?")):
        problem = f"{checked.warning}. Actualízalo con `trenes actualizar {doc['name']}`"
    if problem:
        if no_wait:
            raise UsageError(f"{title}: {problem}. {advice}")
        err.print(escape(f"{title}: {problem}. La compra sigue pendiente. {advice}"))
        return booking["state"]
    purchase.accept(item, booking, checked)
    url, steps = purchase.link(doc, item, booking)
    purchase.set_state(doc, booking, "opened")
    out.print(f"\n[bold]{title}: {booking_price(item, booking)}[/bold]")
    for direction, train in purchase.trains_of(item, booking).items():
        out.print(f"  {planner.DIRECTION_WORDS[direction]}, {day_text(date.fromisoformat(item[direction]))}: "
                  f"{train_text(train)} {train.service} {price_text(train)}")
    for number, step in enumerate(steps, 1):
        out.print(f"  {number}. {escape(step)}")
    if not webbrowser.open(url):
        purchase.set_state(doc, booking, "planned")
        raise UsageError("No se ha abierto el navegador.")
    if no_wait:
        out.print(f"Después de pagar, ejecuta `trenes marcar {doc['name']} --viaje {item['n']} --estado pagado`.")
        return "opened"
    answer = ""
    while answer not in ("p", "n", "d"):
        answer = typer.prompt("Resultado: [p]agado, [n]o pagado, [d]udoso").strip().lower()[:1]
    if answer == "p":
        locator = typer.prompt("Localizador", default="", show_default=False).strip()[:20]
        purchase.set_state(doc, booking, "paid", locator or None)
    else:
        purchase.set_state(doc, booking, "failed" if answer == "n" else "unknown")
    return booking["state"]


@command("marcar", "mark")
def mark(name: PlanName, trip: TripNumber,
         state: Annotated[str, typer.Option("--estado", "--state", help="pagado, fallido o dudoso")],
         operator: Annotated[Optional[str], typer.Option("--operador", "--operator",
                                                         help="Necesario si el viaje tiene varias compras.")] = None,
         part: Annotated[Optional[str], typer.Option("--tramo", "--leg", help="ida o vuelta, si son dos compras.")] = None,
         locator: Annotated[Optional[str], typer.Option("--localizador", "--locator", help="Código de la compra.")] = None,
         ) -> None:
    """Apunta a mano el resultado de una compra."""
    if state not in STATE_INPUT:
        raise UsageError("El estado es pagado, fallido o dudoso.")
    with store.lock():
        doc = store.load_plan(name)
        item = planner.trip_number(doc, trip)
        direction = {"ida": "out", "vuelta": "back", "out": "out", "back": "back", None: None}.get(part, "")
        if direction == "":
            raise UsageError("El tramo es ida o vuelta.")
        hits = [bk for bk in item["bookings"] if operator in (None, bk["operator"])
                and (direction is None or direction in bk["trains"])]
        opened = [bk for bk in hits if bk["state"] in ("opened", "unknown")]
        hits = opened[:1] if len(opened) == 1 else hits
        if len(hits) != 1:
            raise UsageError("Elige una compra con --tramo ida o --tramo vuelta." if hits else "Ninguna compra coincide.")
        purchase.set_state(doc, hits[0], STATE_INPUT[state], locator)
        show_plan(doc)


@command("añadir", "add", "anadir", group=people_app)
def people_add(person: Annotated[str, typer.Argument(metavar="ALIAS", help="Nombre corto, por ejemplo ana.")],
               name: Annotated[str, typer.Option("--nombre", "--name", prompt="Nombre")],
               surname: Annotated[str, typer.Option("--apellidos", "--surname", prompt="Apellidos")],
               card: Annotated[str, typer.Option("--descuento", "--discount",
                                                 prompt=f"Descuento ({', '.join(discounts.CARDS)} o ninguno)",
                                                 help="familia-general, familia-especial, dorada, estudiante o ninguno")]
               = "ninguno") -> None:
    """Añade o cambia un viajero."""
    if not name.strip() or not surname.strip():
        raise UsageError("Hacen falta el nombre y los apellidos.")
    data = store.people()
    data[store.check_name(person)] = {"name": name.strip(), "surname": surname.strip(), "card": discounts.parse(card)}
    store.save_people(data)
    print(f"{person} guardado.")


@command("lista", "list", group=people_app)
def people_list() -> None:
    """Lista los viajeros."""
    if not store.people():
        print("No hay personas. Añade una con `trenes personas añadir`.")
    for person, data in store.people().items():
        card = discounts.CARDS.get(data.get("card") or "")
        print(f"{person}: {data['name']} {data['surname']}" + (f", {card.label}" if card else ""))


@command("quitar", "remove", group=people_app)
def people_remove(person: Annotated[str, typer.Argument(metavar="ALIAS")]) -> None:
    """Quita un viajero."""
    data = store.people()
    if data.pop(person, None) is None:
        raise UsageError(f"No hay nadie con el alias {person!r}.")
    store.save_people(data)
    print(f"{person} quitado.")


@command("guardar", "save", group=profiles_app)
def profile_save(profile: Annotated[str, typer.Argument(metavar="PERFIL", help="Nombre corto, por ejemplo casa.")],
                 name: PlanName,
                 budget: Annotated[Optional[float], typer.Option(
                     "--presupuesto", "--budget", min=0, help="Euros al mes, para todos los viajeros.")] = None,
                 target: Annotated[Optional[float], typer.Option(
                     "--objetivo", "--target", min=0, help="Precio de un viaje para `trenes vigilar`, en euros.")] = None) -> None:
    """Guarda las opciones de un plan para repetirlas."""
    with store.lock():
        doc, saved = store.load_plan(name), store.profiles()
        title = next((n for n in saved if n.casefold() == profile.casefold()), store.check_name(profile))
        saved[title] = profiles.from_plan(doc, *(None if x is None else round(x * 100) for x in (budget, target)))
        doc["profile"] = title
        store.save_profiles(saved)
        planner.save(doc)
    print(f"Perfil {title} guardado con las opciones de {doc['name']}. Crea el mes siguiente con `trenes perfiles usar {title}`.")


def profile_text(profile: dict) -> str:
    a, b = planner.stations(profile)
    days = "ida {} {}".format(*rule_text(profile["out"]))
    days += ", vuelta {} {}".format(*rule_text(profile["back"])) if profile["back"] else ""
    who = ", ".join(profile["people"]) or who_text(profile["cards"])
    parts = [f"{title_name(a.name)} → {title_name(b.name)}", days, who]
    parts += [f"{word} {euros(profile[key])}" for word, key in (("presupuesto", "budget_cents"), ("objetivo", "target_cents"))
              if profile[key]]
    return ", ".join(parts)


def rule_text(text: str) -> tuple[str, str]:
    rule = Rule.parse(text)
    return WEEKDAYS[rule.weekday], str(rule.window)


@command("lista", "list", group=profiles_app)
def profile_list(as_json: Json = False) -> None:
    """Lista los perfiles."""
    saved = store.profiles()
    if as_json:
        return emit(saved)
    if not saved:
        print("No hay perfiles. Guarda uno con `trenes perfiles guardar PERFIL PLAN`.")
    for title, profile in saved.items():
        print(f"{title}: {profile_text(profile)}")


@command("quitar", "remove", group=profiles_app)
def profile_remove(profile: Annotated[str, typer.Argument(metavar="PERFIL")]) -> None:
    """Quita un perfil. Sus planes se conservan."""
    with store.lock():
        title, _ = profiles.load(profile)
        store.save_profiles({k: v for k, v in store.profiles().items() if k != title})
    print(f"Perfil {title} quitado. Sus planes se conservan.")


@command("usar", "use", group=profiles_app)
def profile_use(profile: Annotated[str, typer.Argument(metavar="PERFIL")],
                month: Annotated[Optional[str], typer.Option(
                    "--mes", "--month", help="febrero o 2027-02. Por defecto, el mes siguiente al último plan.")] = None,
                name: Annotated[Optional[str], typer.Option("--nombre", "--name", help="Nombre del plan.")] = None,
                complete: Complete = False, fresh: Fresh = False, as_json: Json = False) -> None:
    """Crea el plan de otro mes con las opciones de un perfil."""
    title, saved = profiles.load(profile)
    made = profiles.plans_of(title, saved)
    month = month or profiles.next_month(made)
    people = ",".join(saved["people"]) or None
    cards = None if people else ",".join(card or "ninguno" for card in saved["cards"])
    limit = saved["max_price_cents"]
    extra = {k: saved[k] for k in ("flexible", "budget_cents") if saved.get(k)}
    doc = create_plan(saved["origin"], saved["destination"], saved["out"], saved["back"], month, None, None, people,
                      None if people else len(saved["cards"]), cards, limit / 100 if limit else None, saved["prefer"],
                      saved.get("arrive_by"), saved.get("direct", False), ",".join(saved["operators"]),
                      name or f"{title}-{month_range(month)[0]:%Y-%m}", False, fresh, False,
                      planned=lambda day: profiles.planned(made, day), profile=title, **extra)
    if complete:
        doc = complete_plan(doc["name"])
    if as_json:
        return emit(doc)
    show_plan(doc)
    if saved["budget_cents"]:
        print_budget(doc, saved["budget_cents"])
    if saved["target_cents"]:
        out.print(f"Para recibir avisos: `trenes vigilar {doc['name']} --objetivo {saved['target_cents'] / 100:g}`.")


def print_budget(doc: dict, budget: int) -> None:
    spent = sum(planner.total(t) or 0 for t in doc["trips"])
    out.print(f"Presupuesto: {euros(budget)}. " + (
        f"Faltan {euros(spent - budget)}. Busca otra combinación con `trenes optimizar {doc['name']} "
        f"--presupuesto {budget / 100:g}`." if spent > budget else
        f"Quedan {euros(budget - spent)}." if all(map(planner.is_complete, doc["trips"])) else
        "No sé si el plan cabe: hay viajes sin precio."))


def saved_option(plan: dict, outcome: optimizer.Outcome) -> None:
    for choice in outcome.choices:
        trip = planner.trip_number(plan, choice.n)
        for direction, key in choice.trains.items():
            if trip["pins"].get(direction) != key:
                trip["pins"][direction] = key
                trip["auto_pins"] = [*trip.get("auto_pins", []), direction]
        planner.choose(plan, trip)


def without_auto_pins(plan: dict) -> dict:
    clean = copy.deepcopy(plan)
    today = parse_day("hoy").isoformat()
    clean["trips"] = [t for t in clean["trips"] if t["out"] >= today or planner.is_locked(t)]
    for trip in clean["trips"]:
        for direction in trip.pop("auto_pins", []):
            trip["pins"].pop(direction, None)
    return clean


def hours(minutes: int) -> str:
    return f"{minutes // 60}h{minutes % 60:02d}"


def print_missing(outcome: optimizer.Outcome) -> None:
    if outcome.complete:
        return
    out.print(f"[yellow]{outcome.priced} de {outcome.trips} viajes con precio completo.[/yellow]")
    for item in outcome.missing:
        out.print(f"[yellow]Falta el viaje {item.n}: {escape(item.reason)}.[/yellow]")


@app.command("optimizar")
def optimise(name: PlanName,
             budget: Annotated[float, typer.Option("--presupuesto", min=0, help="Euros para todo el plan y todos los viajeros.")],
             apply: Annotated[bool, typer.Option("--aplicar", help="Guarda esta combinación en el plan.")] = False,
             partial: Annotated[bool, typer.Option("--parcial", help="Con --aplicar, acepta un plan con viajes sin precio.")] = False,
             as_json: Json = False) -> None:
    """Busca los viajes más cómodos dentro de un presupuesto."""
    if partial and not apply:
        raise UsageError("--parcial se usa con --aplicar.")
    with store.lock():
        doc = store.load_plan(name)
        outcome = optimizer.optimise(without_auto_pins(doc), round(budget * 100), since=parse_day("hoy"))
        if apply and outcome.fits and not outcome.complete and not partial:
            pending = "; ".join(f"viaje {m.n} ({m.reason})" for m in outcome.missing)
            raise UsageError(f"El plan está incompleto y no se ha guardado. Falta: {pending}. "
                             "Añade --parcial para guardar solo los viajes con precio.")
        if apply and outcome.fits:
            for trip in doc["trips"]:
                for direction in trip.pop("auto_pins", []):
                    trip["pins"].pop(direction, None)
            saved_option(doc, outcome)
            doc["budget_cents"] = outcome.budget_cents
            planner.save(doc)
    if as_json:
        return emit({**outcome.to_dict(), "applied": apply and outcome.fits})
    if not outcome.fits:
        out.print(f"[red]No cabe en {euros(outcome.budget_cents)}.[/red] {'Lo más barato es' if outcome.complete else 'Solo los viajes con precio cuestan'} "
                  f"{euros(outcome.total_cents, outcome.estimated)}. Faltan {euros(outcome.short_cents)}.")
        print_missing(outcome)
        raise typer.Exit(1)
    preview = copy.deepcopy(doc)
    if not apply:
        saved_option(preview, outcome)
    show_plan(preview)
    print_missing(outcome)
    if not outcome.complete:
        out.print(f"Subtotal {euros(outcome.total_cents, outcome.estimated)} de {euros(outcome.budget_cents)}. "
                  "Todavía no se sabe si el plan completo cabe."
                  + ("" if apply else " Para guardar solo los viajes con precio, añade --aplicar --parcial."))
        return
    out.print(f"Cabe en {euros(outcome.budget_cents)}. Sobran {euros(outcome.budget_cents - outcome.total_cents)}."
              + ("" if apply else " Para guardarlo, añade --aplicar."))


@app.command("comparar")
def compare(name: PlanName, as_json: Json = False) -> None:
    """Compara combinaciones, de la más barata a la más cómoda."""
    options = optimizer.frontier(without_auto_pins(store.load_plan(name)), since=parse_day("hoy"))
    if as_json:
        return emit([o.to_dict() for o in options])
    table = Table("Total" if options[0].complete else "Subtotal", "Horas de tren", "Transbordos", "Pagos", box=box.SIMPLE_HEAD, pad_edge=False)
    for option in options:
        table.add_row(euros(option.total_cents, option.estimated), hours(option.minutes), str(option.changes),
                      str(option.payments))
    out.print(table)
    print_missing(options[0])
    out.print(f"Elige una con `trenes optimizar {name} --presupuesto TOTAL --aplicar{'' if options[0].complete else ' --parcial'}`.")


def flexible_operators(plan: dict, text: str | None) -> list[str]:
    names = operator_list(text) if text else plan.get("flexible", {}).get("operators", plan["operators"])
    if outside := [o for o in names if o not in plan["operators"]]:
        raise UsageError(f"El plan no usa {', '.join(outside)}. Sus operadores son {', '.join(plan['operators'])}.")
    return names


def option_text(item: flexible.TripOptions, option: flexible.Option) -> str:
    parts = []
    for direction, key in option.choice.trains.items():
        if item.current and item.current.choice.trains[direction] == key:
            continue
        train = planner.train_of(option.trip, direction, key)
        old = planner.train_of(item.trip, direction, item.current.choice.trains[direction]) if item.current else None
        moved = option.trip[direction] != item.trip[direction]
        before = (f" en lugar del {day_text(date.fromisoformat(item.trip[direction]))}" if moved else
                  f" en lugar de las {old.leaves:%H:%M}" if old else "")
        parts.append(f"{'Salir' if direction == 'out' else 'Volver'} el {day_text(train.leaves.date())}"
                     + ("" if moved else f" a las {train.leaves:%H:%M}") + before + f" ({train_text(train)}).")
    return " ".join(parts)


def difference_text(item: flexible.TripOptions, option: flexible.Option) -> str:
    if not item.current:
        return ""
    new, old = option.choice, item.current.choice
    parts = []
    if minutes := new.minutes - old.minutes:
        parts.append(f"{hours(abs(minutes))} {'más' if minutes > 0 else 'menos'} de tren")
    for count, word in ((new.changes - old.changes, "transbordo"), (new.payments - old.payments, "pago")):
        if count:
            parts.append(f"{abs(count)} {word}{'s' * (abs(count) != 1)} {'más' if count > 0 else 'menos'}")
    return f" Cambia: {', '.join(parts)}." if parts else ""


def flexible_flags(plan: dict, margin: int, operators: list[str]) -> str:
    saved = plan.get("flexible", {})
    return ((f" --flexible {margin}" if margin != saved.get("days", 1) else "")
            + (f" --operadores {','.join(operators)}" if set(operators) != set(saved.get("operators", plan["operators"])) else ""))


def change_command(plan: dict, item: flexible.TripOptions, option: flexible.Option, flags: str = "") -> str:
    dates = "".join(f" {flag} {option.trip[d]}" for d, flag in (("out", "--ida"), ("back", "--vuelta"))
                    if option.trip[d] != item.trip[d])
    return f"trenes cambios {plan['name']} --viaje {item.trip['n']}{dates}{flags} --aplicar"


def option_data(item: flexible.TripOptions, option: flexible.Option) -> dict:
    choice, old = option.choice, item.current.choice if item.current else None
    return {"trip": option.n, "out": option.trip["out"], "back": option.trip["back"], "trains": choice.trains,
            "total_cents": choice.total_cents, "saving_cents": item.saving(option), "estimated": choice.estimated,
            "moved_days": option.moved, "minutes": choice.minutes, "changes": choice.changes, "payments": choice.payments,
            "minutes_difference": choice.minutes - old.minutes if old else None,
            "changes_difference": choice.changes - old.changes if old else None,
            "payments_difference": choice.payments - old.payments if old else None}


def changes_data(explored: list[flexible.TripOptions], failed: list[str], best: flexible.Combination) -> dict:
    items = {x.trip["n"]: x for x in explored}
    return {"trips": [{"n": x.trip["n"], "current_cents": x.current.total_cents if x.current else None,
                       "suggestions": [option_data(x, o) for o in x.suggestions()],
                       "options": [option_data(x, o) for o in x.by_days()]} for x in explored],
            "combination": {"changes": [option_data(items[o.n], o) for o in best.options], "total_cents": best.total_cents,
                            "saving_cents": best.saving_cents, "complete": best.complete,
                            "budget_cents": best.budget_cents,
                            "fits": best.fits if best.complete or not best.fits else None},
            "failed": failed}


def print_suggestions(plan: dict, explored: list[flexible.TripOptions], best: flexible.Combination,
                      flags: str = "") -> None:
    found = [(x, o) for x in explored for o in x.suggestions()]
    if not found and not best.options:
        out.print("No hay cambios que merezcan la pena.")
    shown = {x.trip["n"] for x, _ in found}
    small = [(item.saving(o), item.trip["n"]) for item in explored if item.current and item.trip["n"] not in shown
             for o in item.by_days() if item.saving(o) > 0]
    if small:
        saving, number = max(small, key=lambda x: (x[0], -x[1]))
        out.print(f"Hay cambios que ahorran menos, hasta {euros(saving)} en el viaje {number}. "
                  f"Míralos con `trenes cambios {plan['name']} --viaje {number}{flags}`.")
    for item, option in found:
        price = euros(option.total_cents, option.choice.estimated)
        head = (f"ahorra {euros(item.saving(option), option.choice.estimated or item.current.choice.estimated)}"
                if item.current else f"hay trenes por {price}")
        out.print(f"[bold]Viaje {option.n}: {head}.[/bold] {option_text(item, option)}{difference_text(item, option)}")
        out.print(f"  {change_command(plan, item, option, flags)}", soft_wrap=True)
    if best.options:
        trips = ", ".join(str(n) for n in sorted(o.n for o in best.options))
        saving = f" Ahorras {euros(best.saving_cents)}." if best.saving_cents > 0 else ""
        budget = f" --presupuesto {best.budget_cents / 100:g}" if best.budget_cents is not None else ""
        out.print(f"Mejor combinación: cambia {'el viaje' if len(best.options) == 1 else 'los viajes'} {trips}. "
                  f"{'Total' if best.complete else 'Subtotal'} {euros(best.total_cents)}.{saving}")
        out.print(f"  trenes cambios {plan['name']}{budget}{flags} --aplicar", soft_wrap=True)
    if best.budget_cents is not None:
        if not best.fits:
            out.print(f"[red]No cabe en {euros(best.budget_cents)}.[/red] "
                      f"Faltan {euros(best.total_cents - best.budget_cents)}.")
        elif best.complete:
            out.print(f"Cabe en {euros(best.budget_cents)}. Quedan {euros(best.budget_cents - best.total_cents)}.")
        else:
            out.print("Faltan precios. Todavía no se sabe si el plan completo cabe.")


def print_options(plan: dict, item: flexible.TripOptions, flags: str = "") -> None:
    table = Table("Ida", "", *(["Vuelta", ""] if item.trip["back"] else []), box=box.SIMPLE_HEAD, pad_edge=False,
                  padding=(0, 1, 0, 0))
    table.add_column("Total", justify="right", no_wrap=True)
    table.add_column("Diferencia", justify="right", no_wrap=True)
    for option in [*([item.current] if item.current else []), *item.by_days()]:
        row = []
        for direction in planner.directions(option.trip):
            key = option.choice.trains.get(direction)
            row += [day_text(date.fromisoformat(option.trip[direction])),
                    train_text(planner.train_of(option.trip, direction, key)) if key else "comprado"]
        saving = item.saving(option)
        colour = "green" if saving and saving > 0 else "red"
        row += [euros(option.total_cents, option.choice.estimated),
                "actual" if option is item.current else "" if saving is None else "igual" if not saving else
                f"[{colour}]{'-' if saving > 0 else '+'}{euros(abs(saving))}[/]"]
        table.add_row(*row, style="bold" if option is item.current else None)
    out.print(f"[bold]Viaje {item.trip['n']}[/bold]")
    out.print(table)
    out.print(f"Elige una con `trenes cambios {plan['name']} --viaje {item.trip['n']} --ida FECHA"
              f"{' --vuelta FECHA' if item.trip['back'] else ''}{flags} --aplicar`.")


def print_failed(failed: list[str]) -> None:
    for text in failed:
        out.print(f"[yellow]Sin respuesta: {escape(text)}[/yellow]")


def print_iryo_gap(explored: list[flexible.TripOptions]) -> None:
    if any(planner.iryo_missing(o.trip, d)
           for x in explored for o in x.options if o.moved for d in planner.free_directions(o.trip)):
        out.print("Faltan precios de Iryo en algunas fechas. Cópialos con `trenes precios ORIGEN DESTINO --mes MES --iryo`.")


Flexible = Annotated[Optional[int], typer.Option("--flexible", min=0, max=flexible.MAX_DAYS,
                                                 help="Días antes o después de cada fecha.")]


@command("encontrar", "find")
def find_trips(origin: Origin, destination: Destination,
               outbound: Annotated[Optional[str], typer.Option("--ida", "--out", help="viernes@tarde")] = None,
               inbound: Annotated[Optional[str], typer.Option("--vuelta", "--back", help="domingo@noche")] = None,
               month: Annotated[Optional[str], typer.Option("--mes", "--month", help="febrero o 2027-02")] = None,
               start: Annotated[Optional[str], typer.Option("--desde", "--from", help="Primera fecha, en lugar de --mes.")] = None,
               end: Annotated[Optional[str], typer.Option("--hasta", "--to", help="Última fecha, en lugar de --mes.")] = None,
               margin: Flexible = 1,
               budget: Annotated[Optional[float], typer.Option("--presupuesto", min=0,
                                                               help="Euros para todo el plan y todos los viajeros.")] = None,
               people: For = None, adults: Adults = None, cards: Discounts = None,
               max_price: Annotated[Optional[float], typer.Option("--max", "--max-price", min=1,
                                                                  help="Euros por persona y trayecto, con descuento.")] = None,
               prefer: Annotated[str, typer.Option("--prefiere", "--prefer",
                                                   help="mejor, precio, rapido, primero o ultimo")] = "mejor",
               arrive: Annotated[Optional[str], typer.Option("--llega-antes", "--arrive-by",
                                                             help="Última llegada, HH:MM, en cada trayecto.")] = None,
               direct: Direct = False,
               operators: Operators = None,
               name: Annotated[Optional[str], typer.Option("--nombre", "--name", help="Nombre del plan.")] = None,
               replace: Annotated[bool, typer.Option("--reemplazar", "--replace", help="Cambia un plan que ya existe.")] = False,
               fresh: Fresh = False, as_json: Json = False) -> None:
    """Crea un plan y busca fechas cercanas más baratas."""
    margin = 1 if margin is None else margin
    doc = create_plan(origin, destination, outbound, inbound, month, start, end, people, adults, cards, max_price, prefer,
                      arrive, direct, operators, name, replace, fresh, False,
                      flexible={"days": margin, "operators": operator_list(operators)})
    explored, failed = flexible.explore(doc, margin, doc["operators"], progress, fresh)
    best = flexible.combine(doc, explored, None if budget is None else round(budget * 100))
    if as_json:
        return emit({"plan": doc, **changes_data(explored, failed, best)})
    show_plan(doc)
    print_failed(failed)
    print_iryo_gap(explored)
    print_suggestions(doc, explored, best)


@command("cambios", "alternatives")
def find_changes(name: PlanName, trip: OneTrip = None,
                 outbound: Annotated[Optional[str], typer.Option("--ida", "--out", help="Nueva fecha de ida.")] = None,
                 inbound: Annotated[Optional[str], typer.Option("--vuelta", "--back", help="Nueva fecha de vuelta.")] = None,
                 margin: Flexible = None,
                 budget: Annotated[Optional[float], typer.Option("--presupuesto", min=0,
                                                                 help="Euros para todo el plan y todos los viajeros.")] = None,
                 operators: Annotated[Optional[str], typer.Option("--operadores", "--operators",
                                                                  help="Para las fechas nuevas. Por defecto, los del plan.")] = None,
                 apply: Annotated[bool, typer.Option("--aplicar", help="Guarda el cambio en el plan.")] = False,
                 fresh: Fresh = False, as_json: Json = False) -> None:
    """Busca fechas cercanas más baratas para un plan."""
    if (outbound or inbound) and not (trip and apply):
        raise UsageError("--ida y --vuelta se usan con --viaje y --aplicar.")
    if trip and budget is not None:
        raise UsageError("--presupuesto es para todo el plan. No se usa con --viaje.")
    with store.lock():
        doc = store.load_plan(name)
        if trip and planner.trip_number(doc, trip)["skip"]:
            raise UsageError(f"El viaje {trip} está saltado.")
        names = flexible_operators(doc, operators)
        live = copy.deepcopy(doc)
        planner.refresh(live, [t for t in live["trips"] if not t["skip"]], progress, fresh)
        if planner.cards_of(live) != planner.cards_of(doc):
            raise UsageError(f"Ha cambiado el descuento de un viajero. Ejecuta `trenes actualizar {doc['name']}`.")
        margin = doc.get("flexible", {}).get("days", 1) if margin is None else margin
        explored, failed = flexible.explore(live, margin, names, progress, fresh)
        best = flexible.combine(live, explored, None if budget is None else round(budget * 100))
        if apply:
            options = best.options
            if trip:
                item = next(x for x in explored if x.trip["n"] == trip)
                options = [flexible.find(item, parse_day(outbound) if outbound else None,
                                         parse_day(inbound) if inbound else None)]
            elif not best.complete or not best.fits:
                raise UsageError("La combinación no cubre todos los viajes o no cabe en el presupuesto. "
                                 "Aplica los cambios uno a uno con --viaje.")
            flexible.apply(doc, options)
            planner.save(doc)
            remember(doc)
    if as_json:
        return emit({"applied": apply, **({"plan": doc} if apply else {}), **changes_data(explored, failed, best)})
    print_failed(failed)
    if apply:
        show_plan(doc)
        return
    for item in live["trips"]:
        for note in planner.gaps(item) if not item["skip"] else []:
            if "sin consultar" not in note:
                out.print(f"[yellow]Viaje {item['n']}: {escape(note)}[/yellow]")
    print_iryo_gap(explored)
    flags = flexible_flags(doc, margin, names)
    if trip:
        return print_options(live, next(x for x in explored if x.trip["n"] == trip), flags)
    print_suggestions(live, explored, best, flags)


@app.command("historial")
def price_history(name: PlanName) -> None:
    """Muestra cómo han cambiado los precios del plan."""
    doc = store.load_plan(name)
    items = history.changes(doc)
    if not items:
        raise UsageError(f"Todavía no hay precios guardados. Ejecuta `trenes actualizar {name}`.")
    table = Table("#", "Tren", "Primero", "Ahora", "Mínimo", "Consultas", "Desde", box=box.SIMPLE_HEAD, pad_edge=False)
    for item in items:
        colour = "green" if item.current_cents < item.first_cents else "red" if item.current_cents > item.first_cents else "white"
        train = planner.train_of(planner.trip_number(doc, item.trip), item.direction, item.key)
        table.add_row(str(item.trip), f"{planner.DIRECTION_WORDS[item.direction]} {day_text(train.leaves.date())} {train_text(train)}",
                      euros(item.first_cents, item.estimated), f"[{colour}]{euros(item.current_cents, item.estimated)}[/]",
                      euros(item.lowest_cents, item.estimated), str(item.observations), day_text(item.first_seen.date()))
    out.print(table)


def verdict_text(item: advice.Advice, short: bool = False) -> str:
    if item.verdict == "insufficient":
        return "[dim]Datos insuficientes[/dim]"
    if item.verdict == "normal":
        return "Precio normal"
    gap = f"{item.percent:+} %" if short else (f"{abs(item.percent)} % por {'debajo' if item.verdict == 'low' else 'encima'} "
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


@command("aconsejar", "advise")
def give_advice(name: PlanName, trip: OneTrip = None, as_json: Json = False) -> None:
    """Compara los precios de un plan con los que has visto antes."""
    doc = store.load_plan(name)
    if trip:
        planner.trip_number(doc, trip)
    items = advice.for_plan(doc, trip)
    if as_json:
        return emit({"plan": doc["name"], "advice": [item.to_dict() for item in items]})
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


@app.command("vigilar")
def watch_prices(name: Annotated[Optional[str], typer.Argument(metavar="[PLAN]")] = None,
                 every: Annotated[int, typer.Option("--cada", min=3, max=24, help="Horas entre consultas.")] = 6,
                 target: Annotated[Optional[float], typer.Option(
                     "--objetivo", "--target", min=0, help="Avisa cuando un viaje cuesta esto o menos, en euros y para todos "
                     "los viajeros. Con 0 quitas el objetivo.")] = None,
                 saving: Annotated[Optional[str], typer.Option(
                     "--ahorro", "--saving", help="Avisa cuando un viaje baja esto desde el precio inicial: 10 (euros) o "
                     "15%. Con 0 lo quitas.")] = None,
                 lows: Annotated[Optional[bool], typer.Option(
                     "--minimos/--sin-minimos", help="Avisa cuando un tren del plan baja del precio más bajo que has "
                     "guardado.")] = None,
                 margin: Annotated[Optional[int], typer.Option(
                     "--flexible", min=0, max=flexible.MAX_DAYS, help="Busca también días antes o después de cada fecha y "
                     "avisa si merece la pena cambiar. Con 0 lo quitas.")] = None,
                 stop: Annotated[bool, typer.Option("--parar", help="Deja de vigilar el plan.")] = False,
                 once: Annotated[bool, typer.Option("--una-vez", help="Consulta ahora y avisa si hay cambios.")] = False,
                 ) -> None:
    """Consulta los precios cada pocas horas y avisa en este ordenador."""
    options = watch_options(target, saving, lows, margin)
    if options and not name:
        raise UsageError("Di qué plan: `trenes vigilar PLAN`.")
    if not name:
        items = watch.scheduled()
        for item in items:
            print(f"{item.plan}: cada {item.every_hours} horas{''.join(f', {x}' for x in watch_goals(item.plan))}")
            for line in watch_lines(item.plan):
                print(f"  {line}")
        if not items:
            print("No vigilas ningún plan. Empieza con `trenes vigilar PLAN`.")
        return
    if stop:
        print(f"Ya no vigilo {name}." if watch.unschedule(name) else f"No vigilaba {name}.")
        if options:
            set_watch(name, options)
        return
    doc = store.load_plan(name)
    if not once:
        executable = shutil.which("trenes")
        if not executable:
            raise UsageError("No encuentro el comando trenes. Instálalo con `uv tool install .`.")
        out.print(watch.schedule(doc["name"], every, executable))
        if options:
            set_watch(doc["name"], options)
        print_watch_goals(doc["name"])
        if watch.start(doc["name"], executable):
            out.print("La primera consulta empieza ahora, en segundo plano. Para ver el resultado: `trenes vigilar`.")
        else:
            out.print(f"No he podido empezar la primera consulta. Hazla con `trenes vigilar {doc['name']} --una-vez`.")
        out.print(f"El ordenador tiene que estar encendido. Para terminar: `trenes vigilar {doc['name']} --parar`.")
        return
    if options:
        set_watch(doc["name"], options)
    finished = check_once(doc["name"])
    if finished:
        watch.unschedule(doc["name"])


def parse_saving(text: str) -> dict | None:
    clean = text.strip().replace(" ", "").replace(",", ".")
    percent = clean.endswith("%")
    try:
        value = float(clean.removesuffix("%").removesuffix("€"))
    except ValueError:
        value = -1
    if not 0 <= value < (100 if percent else 100_000):
        raise UsageError(f"No entiendo el ahorro {text!r}. Usa euros, por ejemplo 10, o un porcentaje, por ejemplo 15%.")
    if percent:
        return {"percent": value} if value else None
    return {"cents": round(value * 100)} if round(value * 100) else None


def watch_options(target: float | None, saving: str | None, lows: bool | None, margin: int | None) -> dict:
    options = {}
    if target is not None:
        options |= {"target_cents": round(target * 100), "alerted": {}}
    if saving is not None:
        options |= {"saving": parse_saving(saving), "base": {}, "alerted": {}, "offered": {}}
    if lows is not None:
        options["lows"] = lows
    if margin is not None:
        options |= {"flexible": margin, "offered": {}}
    return options


def saving_text(saving: dict) -> str:
    return euros(saving["cents"]) if "cents" in saving else f"{saving['percent']:g} %".replace(".", ",")


def watch_settings(name: str) -> dict:
    return store.load_plan(name).get("watch", {}) if store.existing_plan(name) else {}


def watch_goals(name: str) -> list[str]:
    saved = watch_settings(name)
    goals = []
    if cents := saved.get("target_cents"):
        goals.append(f"objetivo {euros(cents)}")
    if saving := saved.get("saving"):
        goals.append(f"ahorro {saving_text(saving)}")
    if saved.get("lows"):
        goals.append("mínimos")
    if days := saved.get("flexible"):
        goals.append(f"fechas a {days} día{'s' * (days > 1)}")
    return goals


def print_watch_goals(name: str) -> None:
    saved = watch_settings(name)
    if cents := saved.get("target_cents"):
        out.print(f"Aviso si un viaje pendiente baja a {euros(cents)} o menos. "
                  f"Para quitarlo: `trenes vigilar {name} --objetivo 0`.")
    if saving := saved.get("saving"):
        out.print(f"Aviso si un viaje pendiente baja {saving_text(saving)} o más desde el precio inicial. "
                  f"Para quitarlo: `trenes vigilar {name} --ahorro 0`.")
    if saved.get("lows"):
        out.print("Aviso si un tren pendiente baja del precio más bajo que has guardado. "
                  f"Para quitarlo: `trenes vigilar {name} --sin-minimos`.")
    if days := saved.get("flexible"):
        out.print(f"Busco también {days} día{'s' * (days > 1)} antes y después de cada fecha, con más consultas. "
                  f"Para quitarlo: `trenes vigilar {name} --flexible 0`.")


def watch_lines(name: str) -> list[str]:
    saved = watch.status(name)
    if not saved:
        return ["Todavía no ha hecho ninguna consulta."]
    last, good = (saved.get(k) and moment_text(datetime.fromisoformat(saved[k])) for k in ("checked_at", "ok_at"))
    lines = [f"Última consulta correcta: {good or 'ninguna'}."]
    if saved.get("problem"):
        lines.append(f"La última consulta, {last}, ha fallado: {saved['problem']}")
    if saved.get("notified") is False:
        lines.append(f"No he podido mostrar el último aviso. Compruébalo con `trenes ver {name}`.")
    return lines


def set_watch(name: str, options: dict) -> None:
    with store.lock():
        doc = store.load_plan(name)
        settings = {**doc.pop("watch", {}), **options}
        if any(settings.get(k) for k in watch.GOALS):
            doc["watch"] = {k: v for k, v in settings.items() if v or k not in watch.GOALS}
        planner.save(doc)


def check_once(name: str) -> bool:
    try:
        return run_check(name)
    except TrenesError as error:
        watch.save_status(name, checked_at=datetime.now(MADRID).isoformat(timespec="seconds"), problem=error.message)
        raise


def low_events(doc: dict) -> list[watch.Event]:
    try:
        return watch.lows(doc, datetime.now(MADRID))
    except TrenesError as error:
        err.print(f"[yellow]No he comparado los mínimos: {escape(error.message)}[/yellow]")
        return []


def date_events(doc: dict) -> list[watch.Event]:
    settings, names = doc["watch"], flexible_operators(doc, None)
    explored, failed = flexible.explore(doc, settings["flexible"], names, progress)
    print_failed(failed)
    found, settings["offered"] = watch.other_dates(explored, bool(failed), settings.get("saving"), settings.get("offered", {}))
    flags = flexible_flags(doc, settings["flexible"], names)
    events = []
    for item, option in found:
        saving = euros(item.saving(option), option.choice.estimated or item.current.choice.estimated)
        events.append(watch.Event(
            "dates", option.n, item.current.total_cents, option.total_cents,
            f"Viaje {option.n} ({day_text(date.fromisoformat(item.trip['out']))}): otras fechas ahorran {saving}. "
            f"{option_text(item, option)}{difference_text(item, option)} "
            f"Revisa con `trenes cambios {doc['name']} --viaje {option.n}{flags}`."))
    return events


def run_check(name: str) -> bool:
    deadline = time.monotonic() + 120
    while True:
        try:
            with store.lock():
                doc = store.load_plan(name)
                before = copy.deepcopy(doc)
                planner.refresh(doc, [t for t in doc["trips"] if not t["skip"]], progress)
                events = watch.check(before, doc, now=datetime.now(MADRID))
                if doc.get("watch", {}).get("lows"):
                    events += low_events(doc)
                if doc.get("watch", {}).get("flexible"):
                    events += date_events(doc)
                planner.save(doc)
                remember(doc)
            break
        except store.BusyError:
            if time.monotonic() > deadline:
                raise
            time.sleep(5)
    moment = datetime.now(MADRID).isoformat(timespec="seconds")
    failed = watch.failed_operators(doc)
    watch.save_status(name, checked_at=moment, problem=f"{', '.join(o.capitalize() for o in failed)}." if failed else None,
                      **({} if failed else {"ok_at": moment}))
    for event in events:
        print(event.text)
    if events:
        more = f" Y {len(events) - 3} más." if len(events) > 3 else ""
        shown = watch.notify(f"trenes: {name}", " ".join(e.text.rstrip(".") + "." for e in events[:3]) + more)
        watch.save_status(name, notified=shown)
        if not any("Revisa con" in e.text for e in events):
            print(f"Revisa con `trenes ver {name}`.")
        if not shown:
            err.print("[yellow]No he podido mostrar la notificación. El aviso está en este texto.[/yellow]")
    else:
        print("Sin cambios.")
    today = parse_day("hoy").isoformat()
    return not any(t[d] >= today for t in doc["trips"] if not t["skip"] for d in planner.free_directions(t))


@app.command("calendario")
def calendar_file(name: PlanName,
                  everything: Annotated[bool, typer.Option("--todo", help="También los viajes sin pagar.")] = False,
                  target: Annotated[Optional[Path], typer.Option("--archivo", help="Archivo de salida.")] = None) -> None:
    """Crea un archivo .ics con los trenes pagados."""
    doc = store.load_plan(name)
    if not everything and not any(bk["state"] == "paid" for t in doc["trips"] for bk in t["bookings"]):
        raise UsageError("No hay viajes pagados. Añade --todo para incluir los demás.")
    target = target or Path(f"{doc['name']}.ics")
    text = ics.calendar(doc, only_paid=not everything)
    try:
        target.write_bytes(text.encode("utf-8"))
    except OSError:
        raise UsageError(f"No se puede escribir {target}. Comprueba que la carpeta existe y que es un archivo.") from None
    print(f"Calendario guardado en {target}.")


@app.command("interfaz")
def interface(name: Annotated[Optional[str], typer.Argument(metavar="[PLAN]")] = None) -> None:
    """Abre los planes en una pantalla interactiva."""
    from . import tui

    need_terminal("interfaz")
    tui.run(store.load_plan(name)["name"] if name else None)


@app.command()
def version() -> None:
    """Escribe la versión."""
    print(__version__)


def main() -> None:
    try:
        app()
    except TrenesError as error:
        if "--json" in sys.argv:
            print(json.dumps({"error": error.to_dict()}, ensure_ascii=False), file=sys.stderr)
        else:
            err.print(f"[red]Error:[/red] {escape(error.message)}")
        sys.exit(error.exit_code)
