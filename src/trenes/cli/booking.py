import webbrowser
from datetime import date
from typing import Annotated, Optional

import typer
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from trenes import checkout, purchase
from trenes.core import discounts, extras, people
from trenes.core.errors import TrenesError, UsageError
from trenes.core.models import euros, known
from trenes.core.plans import Booking, Direction, Plan, Trip
from trenes.core.schedule import day_text, parse_day
from trenes.planning import planner
from trenes.storage import store

from . import common
from .common import OneTrip, PlanName, TripNumber, confirm, err, out
from .display import booking_price, label, show_plan, train_text
from .fares import Extras, additions, choose_fares, names
from .profiles import ask_missing
from .tracker import Tracker

STATE_INPUT = {"pagado": "paid", "fallido": "failed", "dudoso": "unknown", "paid": "paid", "failed": "failed",
               "unknown": "unknown"}
TERMS = {"ouigo": "https://www.ouigo.com/es/condiciones-generales-de-venta-ouigo",
         "renfe": "Condiciones Generales de Viajeros, Condiciones Generales de la Venta y Política de privacidad "
                  "(están en renfe.com)",
         "iryo": "Condiciones generales de contratación y Política de privacidad (están en iryo.eu)"}
CONTACT = {"ouigo": ("email", "phone"), "renfe": ("email", "phone", "document_type", "document"),
           "iryo": ("email", "phone", "document_type", "document")}


def buy(name: PlanName, trip: OneTrip = None,
        yes: Annotated[bool, typer.Option("--si", "--yes", help="Aprueba el plan sin preguntar.")] = False,
        no_wait: Annotated[bool, typer.Option("--sin-esperar", "--no-wait", help="Abre una compra y termina.")] = False,
        dry_run: Annotated[bool, typer.Option("--enlaces", "--dry-run", help="Escribe los enlaces. No abre nada.")] = False,
        wanted: Extras = None,
        link_only: Annotated[bool, typer.Option("--solo-enlace", "--link-only",
                                                help="No rellena la web. Abre el enlace en tu navegador.")] = False,
        seat: Annotated[Optional[str], typer.Option("--asiento", "--seat", help="ventana o pasillo, en la compra guiada "
                                                    "de Renfe, Ouigo e Iryo. Añade el extra asiento.")] = None,
        ) -> None:
    """Abre cada compra lista para que pagues."""
    if seat is not None and seat not in checkout.SEATS:
        raise UsageError(f"El asiento es {' o '.join(checkout.SEATS)}.")
    wants = extras.parse(wanted) if wanted is not None or yes or no_wait else None
    if seat:
        wants = {**(wants or {}), "asiento": 1}
    if not dry_run and not (yes and no_wait):
        common.need_terminal("comprar")
    with store.lock():
        doc = store.load_plan(name)
        items = [t for t in ([planner.trip_number(doc, trip)] if trip else doc["trips"]) if not t["skip"]]
        stuck = [t["n"] for t in items for bk in t["bookings"] if bk["state"] in ("opened", "unknown")]
        today = parse_day("today")
        work = [(t, bk) for t in items for bk in t["bookings"]
                if bk["state"] in ("planned", "failed") and t["n"] not in stuck
                and first_day(t, bk) >= today]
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
        if store.saved_cards(doc) != discounts.cards_of(doc):
            raise UsageError(f"Ha cambiado el descuento de una persona. Ejecuta `trenes actualizar {name}`.")
        show_plan(doc)
        amount = sum(bk["total_cents"] for _, bk in work)
        guess = any(planner.is_estimated(t, bk) for t, bk in work)
        if not link_only and not no_wait:
            for operator in dict.fromkeys(bk["operator"] for t, bk in work if purchase.can_guide(doc, t, bk)):
                out.print(f"Si sigues, acepto por ti las condiciones de {operator.capitalize()}: {TERMS[operator]}",
                          soft_wrap=True)
        if not yes and not confirm(
                f"¿Abrir {len(work)} compra{'s' * (len(work) != 1)} por {euros(amount, guess)}? Pagas en cada web"):
            return
        queue = list(dict((t["n"], t) for t, _ in work).values())
        for position, item in enumerate(queue, 1):
            if len(queue) > 1:
                out.print(f"\n[bold]Viaje {item['n']}: {position} de {len(queue)}[/bold]")
            buy_trip(doc, item, [bk for t, bk in work if t is item], no_wait, wants, not link_only, seat)
            if no_wait:
                return
        show_plan(doc)


def buy_trip(doc: Plan, item: Trip, bookings: list[Booking], no_wait: bool,
             wants: extras.Wants | None = None, guided: bool = True, seat: str | None = None) -> str | None:
    advice = f"Ejecuta `trenes actualizar {doc['name']}`."
    for booking in bookings if len(bookings) > 1 else []:
        if problem := purchase.check(doc, item, booking).problem:
            text = f"Viaje {item['n']}, {booking['operator']}: {problem}. No abro ninguna compra de este viaje. {advice}"
            if no_wait:
                raise UsageError(text)
            err.print(escape(text))
            return None
    state = None
    for index, booking in enumerate(bookings):
        state = run_booking(doc, item, booking, no_wait, advice, wants, guided, seat)
        if no_wait or state in ("unknown", "planned"):
            return state
        if state != "paid" and index + 1 < len(bookings) and not confirm(
                f"Viaje {item['n']}: falta una parte. ¿Abrir la otra compra de este viaje?"):
            return state
    return state


def run_booking(doc: Plan, item: Trip, booking: Booking, no_wait: bool, advice: str,
                wants: extras.Wants | None = None, guided: bool = True, seat: str | None = None) -> str:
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
    chosen = fares_for(title, doc["adults"], checked, no_wait, wants)
    if chosen is None:
        return booking["state"]
    purchase.accept(item, booking, checked)
    purchase.pick_fares(booking, chosen)
    guided = guided and not no_wait and purchase.can_guide(doc, item, booking) and contact_ready(doc, booking["operator"])
    if guided and booking["operator"] in ("renfe", "ouigo", "iryo") and not seat:
        seat = ask_seat(chosen)
    url, steps = purchase.link(doc, item, booking)
    purchase.set_state(doc, booking, "opened")
    summary(title, item, booking, chosen)
    window = guide(url, booking["operator"], purchase.order(doc, item, booking, seat)) if guided else None
    try:
        return finish(doc, item, booking, url, steps, no_wait, bool(window))
    finally:
        if window:
            window.close()


def summary(title: str, item: Trip, booking: Booking, chosen: dict[Direction, extras.Quote]) -> None:
    rows = []
    for direction, found in purchase.trains_of(item, booking).items():
        q = chosen[direction]
        train = known(found)
        rows.append((f"{planner.DIRECTION_WORDS[direction].capitalize()}, {day_text(date.fromisoformat(known(item[direction])))}",
                     f"{train_text(train)} {train.service} {escape(q.fare.name)} "
                     f"{euros(q.total_cents, train.estimated or q.approx)}" + (f", con {additions(q)}" if q.paid else "")))
    if not out.is_terminal:
        out.print(f"\n[bold]{title}: {booking_price(item, booking)}[/bold]")
        for what, text in rows:
            out.print(f"  {what[0].lower() + what[1:]}: {text}")
        return
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold", no_wrap=True)
    grid.add_column()
    for what, text in rows:
        grid.add_row(what, text)
    out.print(Panel(grid, title=f"[bold]{escape(title)}[/bold]", subtitle=booking_price(item, booking), expand=False,
                    border_style="cyan", padding=(0, 1)))


def ask_seat(chosen: dict[Direction, extras.Quote]) -> str | None:
    if not any("asiento" in p.offer.covers for q in chosen.values() for p in q.picks):
        return None
    answer = typer.prompt("Asiento: [v]entana, [p]asillo, o Intro para elegirlo tú en Chrome", default="",
                          show_default=False).strip().lower()[:1]
    return {"v": "ventana", "p": "pasillo"}.get(answer)


def contact_ready(doc: Plan, operator: str) -> bool:
    data = store.people()
    person = doc["people"][0]
    keys = CONTACT[operator]
    if operator == "ouigo":
        for other, card in zip(doc["people"], discounts.cards_of(doc)):
            fields = ("document_type", "document", "region", "card_number")
            if card in discounts.FAMILY and any(f.key in fields for f in people.missing(data[other])):
                out.print(f"Ouigo pide el documento y los datos de familia numerosa de {escape(data[other]['name'])}.")
                data[other] = ask_missing(data[other], fields)
                store.save_people(data)
    if operator == "iryo":
        for other, card in zip(doc["people"], discounts.cards_of(doc)):
            family = ("region", "card_number")
            if card in discounts.FAMILY and any(f.key in family for f in people.missing(data[other])):
                out.print(f"Iryo pide los datos de familia numerosa de {escape(data[other]['name'])}.")
                data[other] = ask_missing(data[other], family)
                store.save_people(data)
    if operator == "renfe":
        for other, card in list(zip(doc["people"], purchase.renfe_cards(doc)))[1:]:
            wanted = ("birth", "region", "card_number") if card in discounts.FAMILY else ("card_number",) if card else ()
            if wanted and any(f.key in wanted for f in people.missing(data[other])):
                out.print(f"Renfe pide los datos del descuento de {escape(data[other]['name'])}.")
                data[other] = ask_missing(data[other], wanted)
                store.save_people(data)
    if operator in ("renfe", "iryo"):
        for other in doc["people"][1:]:
            needed = ("document_type", "document")
            if any(f.key in needed for f in people.missing(data[other])):
                out.print(f"{operator.capitalize()} pide el documento de {escape(data[other]['name'])}.")
                data[other] = ask_missing(data[other], needed)
                store.save_people(data)
    what = "el email, el teléfono y el documento" if "document" in keys else "el email y el teléfono"
    if operator == "renfe" and purchase.renfe_cards(doc)[0] in discounts.FAMILY:
        keys += "birth", "region", "card_number"
        what = "el email, el teléfono, el documento y los datos de familia numerosa"
    elif operator == "renfe" and purchase.renfe_cards(doc)[0] == "dorada":
        keys += ("card_number",)
        what = "el email, el teléfono, el documento y el número de la Tarjeta Dorada"
    if any(field.key in keys for field in people.missing(data[person])):
        out.print(f"{operator.capitalize()} pide {what} de {escape(data[person]['name'])}.")
        data[person] = ask_missing(data[person], keys)
        store.save_people(data)
    return bool(data[person].get("email") and data[person].get("phone"))


def guide(url: str, operator: str, order: checkout.Order) -> checkout.Window | None:
    window = checkout.Window(profile=checkout.PROFILES.get(operator, "chrome"))
    try:
        out.print(f"Abro Chrome y relleno la web de {operator.capitalize()}. No cierres la ventana.")
        window.open(url)
    except TrenesError as error:
        err.print(f"{error.message} Uso el enlace normal.")
        return None
    cls = checkout.GUIDES[operator]
    try:
        with Tracker(operator, cls.steps, out) as tracker:
            say, progress = tracker.callbacks()
            cls(window, order, say, progress=progress).run()
    except checkout.Closed as error:
        err.print(error.message)
    except BaseException:
        window.close()
        raise
    return window


def finish(doc: Plan, item: Trip, booking: Booking, url: str, steps: list[str], no_wait: bool, in_window: bool) -> str:
    for number, step in enumerate([] if in_window else steps, 1):
        out.print(f"  {number}. {escape(step)}")
    if not in_window and not webbrowser.open(url):
        purchase.set_state(doc, booking, "planned")
        raise UsageError("No se ha abierto el navegador.")
    if no_wait:
        out.print(f"Después de pagar, ejecuta `trenes marcar {doc['name']} --viaje {item['n']} --estado pagado`.")
        return "opened"
    answer = ""
    while answer not in ("p", "n", "d", "s"):
        answer = typer.prompt("Resultado: [p]agado, [n]o pagado, [d]udoso, [s]altar este viaje").strip().lower()[:1]
    if answer == "s":
        purchase.set_state(doc, booking, "planned")
        out.print("Viaje saltado. Sigue pendiente.")
    elif answer == "p":
        locator = typer.prompt("Localizador", default="", show_default=False).strip()[:20]
        purchase.set_state(doc, booking, "paid", locator or None)
    else:
        purchase.set_state(doc, booking, "failed" if answer == "n" else "unknown")
    return booking["state"]


def first_day(trip: Trip, booking: Booking) -> date:
    direction: Direction = next(iter(booking["trains"]))
    return parse_day(known(trip[direction]))


def fares_for(title: str, adults: int, checked: purchase.Check, no_wait: bool,
              wants: extras.Wants | None) -> dict[Direction, extras.Quote] | None:
    trains = checked.trains
    if no_wait or wants == {} or not any(map(extras.known, trains.values())):
        chosen = {d: extras.quotes(t, wants or {}, adults)[0] for d, t in trains.items()}
    else:
        chosen, wants = choose_fares(trains, adults, wants, lambda text: typer.prompt(
            text, default="", show_default=False).strip())
    missing = list(dict.fromkeys(code for q in chosen.values() for code in q.missing))
    if missing:
        text = f"{title}: este tren no ofrece, o no da el precio de: {names(missing)}"
        if no_wait:
            raise UsageError(f"{text}. Compara trenes con `trenes tarifas`.")
        if not confirm(f"{text}. ¿Continuar sin eso?"):
            return None
    return chosen


def mark(name: PlanName, trip: TripNumber,
         state: Annotated[str, typer.Option("--estado", "--state", help="pagado, fallido o dudoso")],
         operator: Annotated[Optional[str], typer.Option("--operador", "--operator",
                                                         help="Necesario si el viaje tiene varias compras.")] = None,
         part: Annotated[Optional[str], typer.Option("--tramo", "--leg", help="ida o vuelta, si son dos compras.")] = None,
         locator: Annotated[Optional[str], typer.Option("--localizador", "--locator", help="Código de la compra.")] = None,
         ) -> None:
    """Apunta a mano el resultado de una compra."""
    show_plan(mark_result(name, trip, state, operator, part, locator))


def mark_result(name: str, trip: int, state: str, operator: str | None, part: str | None,
                locator: str | None) -> Plan:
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
    return doc
