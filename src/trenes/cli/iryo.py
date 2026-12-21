import os
import select
import sys
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Annotated, Optional

import typer

from trenes.core.errors import UsageError
from trenes.core.models import OPERATORS, Train, euros, known
from trenes.core.plans import Direction, Plan
from trenes.core.schedule import Window, day_text, parse_day, parse_time
from trenes.core.stations import Station, iryo_serves
from trenes.operators import iryo as iryo_shop
from trenes.planning import planner
from trenes.storage import cache, copies, quota, store

from . import common
from .common import OneTrip, PlanName, confirm, err, out, remember
from .display import moment_text, show_plan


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


def copy_iryo_days(ways: list[tuple[Station, Station]], days: list[list[date]], fresh: bool) -> None:
    pages = [IryoPage(None, direction, x, y, day)
             for direction, (x, y), wanted in zip(planner.DIRECTIONS, ways, days) for day in wanted
             if iryo_serves(x, y) and (fresh or not copies.find(x, y, day, Window(), [None]))]
    read_iryo_groups(pages, 8, 1, lambda page, trains: copies.save(page.origin, page.destination, page.day, trains))


def need_iryo_copies(command: str, operators: list[str], as_json: bool) -> list[str]:
    if as_json:
        raise UsageError("Usa --iryo o --json, no los dos. Las copias de Iryo valen 12 horas también para --json.")
    common.need_terminal(command)
    return [o for o in OPERATORS if o in operators or o == "iryo"]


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
    direction: Direction
    origin: Station
    destination: Station
    day: date

    @property
    def title(self) -> str:
        trip = f"viaje {self.trip}, " if self.trip else ""
        return f"{trip}{planner.DIRECTION_WORDS[self.direction]} {day_text(self.day)}"

    def problem(self, text: str) -> str | None:
        return iryo_shop.page_problem(text, self.origin, self.destination, self.day)


def iryo_pages(doc: Plan, trip: int | None, only_above: float | None, again: bool) -> list[IryoPage]:
    a, b = planner.stations(doc)
    pages = []
    for item in [planner.trip_number(doc, trip)] if trip else doc["trips"]:
        amount = planner.total(item)
        if item["skip"] or only_above is not None and amount is not None and amount <= only_above * 100:
            continue
        for direction in planner.free_directions(item):
            checked = item["checks"][direction].get("iryo")
            status = checked["status"] if checked else None
            if status == "not_served" or (status in planner.ANSWERED and not again):
                continue
            x, y = (a, b) if direction == "out" else (b, a)
            pages.append(IryoPage(item["n"], direction, x, y, parse_day(known(item[direction]))))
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
    return known(problems.pop()) if len(problems) == 1 else "Esa página no es de ninguna búsqueda pendiente."


def read_iryo_pages(pages: list[IryoPage], adults: int, save: Callable[[IryoPage, list[Train]], None]) -> bool:
    pending = list(pages)
    done: list[IryoPage] = []
    out.print("Copia cada página entera (Cmd+A, Cmd+C)" + (", en cualquier orden" if len(pages) > 1 else "")
              + ". La leo sola, sin volver aquí. También puedes pegarla aquí.")
    out.print(f"[dim]m + Intro: a mano{' la primera pendiente' if len(pages) > 1 else ''}. "
              "s + Intro: saltarla. t + Intro: terminar.[/dim]")
    seen = clipboard()
    for shown in pages:
        url = iryo_shop.link(shown.origin, shown.destination, shown.day)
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
            low = min(t.cents for t in trains) // adults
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


def ask_iryo_train(a: Station, b: Station, day: date, adults: int) -> list[Train] | None:
    trains: list[Train] = []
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


def iryo(name: PlanName, trip: OneTrip = None,
         only_above: Annotated[Optional[float], typer.Option("--mas-de", "--only-above",
                                                             help="Solo viajes con un total mayor.")] = None,
         again: Annotated[bool, typer.Option("--otra-vez", "--again", help="También viajes con precio de Iryo.")] = False,
         at_once: Annotated[int, typer.Option("--a-la-vez", "--at-once", min=1, max=10,
                                              help="Páginas abiertas al mismo tiempo.")] = 8) -> None:
    """Añade los precios de Iryo que copias de su web."""
    common.need_terminal("iryo")
    with store.lock():
        doc = store.load_plan(name)
        if "iryo" not in doc["operators"]:
            raise UsageError("Este plan no incluye Iryo.")

        def save(page: IryoPage, trains: list[Train]) -> None:
            copies.save(page.origin, page.destination, page.day, trains, doc["adults"])
            planner.set_iryo(doc, planner.trip_number(doc, known(page.trip)), page.direction, trains)
            planner.save(doc)
            remember(doc)

        read_iryo_groups(iryo_pages(doc, trip, only_above, again), at_once, doc["adults"], save)
        show_plan(doc)
