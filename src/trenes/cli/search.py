import time
import webbrowser
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Annotated, Any, Optional

import typer
from rich import box
from rich.markup import escape
from rich.table import Table

from trenes.core import discounts
from trenes.core.errors import UsageError
from trenes.core.models import OPERATORS, SearchResult, Train, euros, known, useful
from trenes.core.plans import Direction, with_kids
from trenes.core.schedule import (
    MONTHS,
    WEEKDAYS,
    Window,
    day_text,
    parse_day,
    parse_time,
    parse_weekdays,
)
from trenes.core.stations import Station, find, resolve, title_name
from trenes.operators import iryo as iryo_shop
from trenes.operators import ouigo as ouigo_shop
from trenes.operators import renfe as renfe_shop
from trenes.planning import planner, prices
from trenes.storage import cache, history

from .common import (
    Adults,
    Babies,
    Children,
    Complete,
    CopyIryo,
    Destination,
    Direct,
    Discounts,
    For,
    Fresh,
    Json,
    Operators,
    Origin,
    Times,
    emit,
    err,
    operator_list,
    out,
    party,
    progress,
    route,
    save_history,
)
from .display import (
    PRICE_WORDS,
    label,
    price_text,
    print_ages,
    print_times,
    print_trains,
    who_text,
)
from .iryo import copy_iryo_days, fill_iryo, need_iryo_copies


def station_rows(query: str) -> list[dict[str, Any]]:
    return [s.to_dict() for s in find(query)]


def stations(query: Annotated[str, typer.Argument(metavar="NOMBRE")], as_json: Json = False) -> None:
    """Busca una estación o su código."""
    if as_json:
        return emit(station_rows(query))
    hits = find(query)
    if not hits:
        resolve(query)
    table = Table("Código", "Estación", "Operadores")
    for s in hits:
        table.add_row(s.code, escape(s.name), " ".join(label(o) for o in OPERATORS if s.code_for(o)))
    out.print(table)


@dataclass
class Search:
    origin: Station
    destination: Station
    first: date
    last: date | None
    travellers: list[str | None]
    kids: int
    little: int
    sort: str
    found: dict[Direction, list[SearchResult]]

    @property
    def results(self) -> list[SearchResult]:
        return [r for results in self.found.values() for r in results]

    def to_dict(self) -> dict[str, Any]:
        return {"origin": self.origin.to_dict(), "destination": self.destination.to_dict(),
                "adults": len(self.travellers), "cards": self.travellers, "children": self.kids, "babies": self.little,
                "coverage": planner.coverage(self.results),
                "out": [r.to_dict() for r in self.found["out"]], "back": [r.to_dict() for r in self.found["back"]]}

    def all_failed(self) -> bool:
        answered = [r for r in self.results if r.status not in ("not_checked", "not_served")]
        return bool(answered) and all(r.status not in ("ok", "no_trains") for r in answered)


def find_trains(origin: str, destination: str, day: str | None, back: str | None, after: str, before: str,
                people: str | None, adults: int | None, cards: str | None, operators: str | None, sort: str,
                direct: bool, open_page: str | None = None, copy_iryo: bool = False, fresh: bool = False,
                times: bool = False, as_json: bool = False, children: int | None = None,
                babies: int | None = None) -> Search:
    if not day:
        raise UsageError("Falta la fecha. Por ejemplo: -d viernes")
    a, b = route(origin, destination)
    first, last = parse_day(day), parse_day(back) if back else None
    if first < parse_day("hoy"):
        raise UsageError(f"La fecha {day_text(first, True)} ya ha pasado.")
    if last and last < first:
        raise UsageError("La vuelta es anterior a la ida.")
    _, travellers, kids, little, _ = party(people, adults, cards, children, babies, [first, *([last] if last else [])])
    sort = {"hora": "time", "precio": "price"}.get(sort, sort)
    if sort not in ("time", "price"):
        raise UsageError("El orden es hora o precio.")
    if open_page and open_page not in OPERATORS:
        raise UsageError(f"Los operadores son {', '.join(OPERATORS)}.")
    window = Window(parse_time(after), parse_time(before))
    if window.start > window.end:
        raise UsageError("La hora de --desde es posterior a la de --hasta.")
    request = planner.Request(a, b, first, last, window, window, travellers, kids, little)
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
    return Search(a, b, first, last, travellers, kids, little, sort, found)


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
           copy_iryo: CopyIryo = False, fresh: Fresh = False, times: Times = False, as_json: Json = False,
           children: Children = None, babies: Babies = None) -> None:
    """Busca una fecha, o una ida y vuelta."""
    result = find_trains(origin, destination, day, back, after, before, people, adults, cards, operators, sort, direct,
                         open_page, copy_iryo, fresh, times, as_json, children, babies)
    a, b, first, last, found = result.origin, result.destination, result.first, result.last, result.found
    travellers, kids, little = result.travellers, result.kids, result.little
    if as_json:
        emit(result.to_dict())
    sides: tuple[tuple[Direction, date | None], ...] = (("out", first), ("back", last))
    for direction, when in sides:
        if as_json or not when:
            continue
        x, y = (a, b) if direction == "out" else (b, a)
        trains = [t for r in found[direction] for t in r.trains]
        shown = trains if everything else useful(trains)
        title = f"{escape(title_name(x.name))} → {escape(title_name(y.name))}, {day_text(when, True)}, {who_text(travellers, kids, little)}"
        if shown:
            print_trains(shown, title, sort=result.sort)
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
        answers = [r for r in result.results if r.fetched_at]
        print_ages({o: [r.fetched_at for r in answers if r.fetched_at and r.operator == o] for o in OPERATORS},
                   any(r.cached for r in answers))
    if open_page:
        open_search(open_page, a, b, first, last, travellers)
    if result.all_failed():
        raise typer.Exit(5)


HEAT = ("green", "yellow3", "red")


def heat_limits(rows: list[prices.DayPrice]) -> tuple[int, int] | None:
    cents = sorted(r.best.total_cents or 0 for r in rows if r.best)
    if len(cents) < 3 or cents[0] == cents[-1]:
        return None
    low, high = cents[0], cents[-1]
    step = 100 if high - low >= 600 else 10
    return (low + (high - low) // 3) // step * step, (low + 2 * (high - low) // 3) // step * step


def heat_colour(cents: int, limits: tuple[int, int] | None) -> str:
    if limits is None:
        return HEAT[0]
    return HEAT[0] if cents <= limits[0] else HEAT[1] if cents <= limits[1] else HEAT[2]


def heat_text(text: str, cents: int, limits: tuple[int, int] | None, bold: bool) -> str:
    return f"[{'bold ' if bold else ''}{heat_colour(cents, limits)}]{text}[/]"


def heat_legend(rows: list[prices.DayPrice]) -> str | None:
    limits = heat_limits(rows)
    if limits is None:
        return None
    cents = [r.best.total_cents or 0 for r in rows if r.best]
    first, second = euros(limits[0]), euros(limits[1])
    return (f"[{HEAT[0]}]■[/] barato hasta {first}  [{HEAT[1]}]■[/] normal hasta {second}  "
            f"[{HEAT[2]}]■[/] caro hasta {euros(max(cents))}")


def month_grid(rows: list[prices.DayPrice]) -> Table:
    table = Table(*WEEKDAYS, box=box.SIMPLE_HEAD, pad_edge=False, padding=0)
    for column in table.columns:
        column.justify, column.min_width = "right", 10
    best = prices.cheapest(rows)
    limits = heat_limits(rows)
    cells = {}
    for row in rows:
        text = PRICE_WORDS.get(row.status, "")
        if top := row.best:
            text = euros(top.total_cents, known(top.train).estimated)
            text = heat_text(text, top.total_cents or 0, limits, row in best)
        cells[row.day] = f"[dim]{row.day.day}[/dim]\n{text}"
    monday = rows[0].day - timedelta(days=rows[0].day.weekday())
    while monday <= rows[-1].day:
        table.add_row(*(cells.get(monday + timedelta(days=n), "") for n in range(7)))
        monday += timedelta(days=7)
    return table


def month_detail(rows: list[prices.DayPrice]) -> Table:
    table = Table("Día", *(label(o) for o in OPERATORS), box=box.SIMPLE_HEAD, pad_edge=False, padding=(0, 2, 0, 0))
    best = prices.cheapest(rows)
    limits = heat_limits(rows)
    for row in rows:
        cells = []
        for quote in row.quotes:
            text = PRICE_WORDS.get(quote.status, "")
            if quote.train:
                price = price_text(quote.train)
                low = row in best and quote.total_cents == known(row.best).total_cents
                text = f"{heat_text(price, quote.total_cents or 0, limits, low)} {quote.train.leaves:%H:%M}"
            cells.append(text)
        table.add_row(day_text(row.day), *cells)
    return table


def print_month(rows: list[prices.DayPrice], title: str, asked: list[str], detail: bool) -> None:
    out.print(f"[bold]{title}[/bold]")
    out.print(month_detail(rows) if detail else month_grid(rows))
    if legend := heat_legend(rows):
        out.print(legend)
    best = prices.cheapest(rows)
    if best:
        names = ", ".join(day_text(r.day) for r in best) if len(best) <= 5 else f"{len(best)} días en verde"
        out.print(f"Más barato: {names}, {price_text(known(known(best[0].best).train))}.")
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
        labels = [label(o) + (f" ({unseen} días)" if (unseen := sum(r.quote(o).status == "not_checked" for r in rows)) < len(rows)
                             else "") for o in missing]
        out.print(f"Sin consultar: {', '.join(labels)}. Pueden tener precios más bajos.")


@dataclass
class Month:
    origin: Station
    destination: Station
    days: list[date]
    weekdays: list[int] | None
    window: Window
    direct: bool
    travellers: list[str | None]
    kids: int
    little: int
    asked: list[str]
    ways: list[tuple[Station, Station]]
    found: list[list[prices.DayPrice]]

    @property
    def quotes(self) -> list[prices.Quote]:
        return [q for rows in self.found for r in rows for q in r.quotes]

    def to_dict(self) -> dict[str, Any]:
        return {"origin": self.origin.to_dict(), "destination": self.destination.to_dict(),
                "adults": len(self.travellers), "cards": self.travellers, "children": self.kids, "babies": self.little,
                "month": f"{self.days[0]:%Y-%m}", "weekdays": self.weekdays, "window": str(self.window),
                "direct": self.direct, "out": [r.to_dict() for r in self.found[0]],
                "back": [r.to_dict() for r in self.found[1]] if len(self.found) > 1 else []}

    def all_failed(self) -> bool:
        answered = [q for q in self.quotes if q.status not in ("not_checked", "not_served")]
        return bool(answered) and all(q.status == "failed" for q in answered)


def find_month(origin: str, destination: str, month: str | None, weekdays: str | None, window: str, both: bool,
               people: str | None, adults: int | None, cards: str | None, direct: bool, operators: str | None,
               copy_iryo: bool = False, complete: bool = False, fresh: bool = False, times: bool = False,
               as_json: bool = False, children: int | None = None, babies: int | None = None) -> Month:
    if not month:
        raise UsageError("Falta el mes. Por ejemplo: --mes febrero")
    a, b = route(origin, destination)
    chosen = parse_weekdays(weekdays) if weekdays is not None else None
    days, hours_wanted = prices.days_of(month, chosen), Window.parse(window)
    _, travellers, kids, little, _ = party(people, adults, cards, children, babies, days)
    asked = operator_list(operators)
    if copy_iryo:
        asked = need_iryo_copies("precios --iryo", asked, as_json)
    ways = [(a, b), (b, a)] if both else [(a, b)]
    if copy_iryo:
        copy_iryo_days(ways, [days] * len(ways), fresh)

    def keep(trains: list[tuple[str, str, Train]]) -> None:
        save_history(lambda: history.record(trains, len(travellers),
                                            with_kids(travellers, kids, little)))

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
                                             keep, kids, little))
    if complete and "iryo" in asked:
        def ask_iryo() -> None:
            for n, (x, y) in enumerate(ways):
                if late := [r.day for r in prices.needs_iryo(found[n])]:
                    found[n] = prices.replace_iryo(found[n], prices.month_prices(
                        x, y, late, hours_wanted, travellers, ["iryo"], direct, progress, False, stats, keep, kids,
                        little))

        fill_iryo(lambda: sum(len(prices.needs_iryo(rows)) for rows in found), ask_iryo)
    if times:
        print_times(stats, start)
    return Month(a, b, days, chosen, hours_wanted, direct, travellers, kids, little, asked, ways, found)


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
               fresh: Fresh = False, times: Times = False, as_json: Json = False, children: Children = None,
               babies: Babies = None) -> None:
    """Muestra el precio más bajo de cada día de un mes."""
    result = find_month(origin, destination, month, weekdays, window, both, people, adults, cards, direct, operators,
                        copy_iryo, complete, fresh, times, as_json, children, babies)
    if as_json:
        emit(result.to_dict())
    else:
        days, hours_wanted = result.days, result.window
        hours_text = "" if hours_wanted == Window() else f", {hours_wanted}"
        for (x, y), rows in zip(result.ways, result.found):
            print_month(rows, f"{escape(title_name(x.name))} → {escape(title_name(y.name))}, {MONTHS[days[0].month - 1]} "
                              f"{days[0].year}{hours_text}, {who_text(result.travellers, result.kids, result.little)}",
                        result.asked, detail)
        quotes = result.quotes
        if any(q.train and q.train.estimated for q in quotes):
            out.print("[dim]≈ Precio calculado. El precio final está en la web.[/dim]")
        answers = [q for q in quotes if q.fetched_at]
        print_ages({o: [q.fetched_at for q in answers if q.fetched_at and q.operator == o] for o in OPERATORS},
                   any(q.cached for q in answers))
    if result.all_failed():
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
