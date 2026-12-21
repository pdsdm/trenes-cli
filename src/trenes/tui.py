import asyncio
import copy
import re
import time
from collections.abc import Callable
from datetime import date
from typing import Any, cast

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.events import Resize
from textual.screen import ModalScreen, Screen
from textual.widgets import DataTable, Footer, Input, Static

from trenes import purchase
from trenes.core import discounts
from trenes.core.errors import TrenesError, UsageError
from trenes.core.models import Train, euros, known, travellers_text, useful
from trenes.core.plans import Direction, Plan, Trip, kids_of
from trenes.core.schedule import day_text, parse_day
from trenes.core.stations import short_name, title_name
from trenes.formatting import (
    STATE_WORDS,
    changes_text,
    duration,
    service_suffix,
    train_kind,
    train_times,
)
from trenes.planning import planner
from trenes.storage import history, store

COLOURS = {"renfe": "#d7a0ff", "ouigo": "#5fd7ff", "iryo": "#ff5f5f"}
RED = "#ff6b6b"
STATE_COLOURS = {"paid": "green", "opened": "yellow", "unknown": "yellow", "failed": RED}
WIDE = 110
SAVE_TRIES = 10
SAVE_PAUSE = 0.5
CHOICES = ("skip", "pins", "auto_pins", "no_limit")


class ReplacedError(TrenesError):
    pass


def current(name: str, created: str | None) -> Plan:
    plan = store.load_plan(name)
    if plan.get("created") != created:
        raise ReplacedError(f"Otro comando ha reemplazado el plan {name!r}. Vuelve a la lista y ábrelo otra vez.")
    return plan


def change(name: str, created: str | None, n: int, action: Callable[[Plan, Trip], None]) -> Plan:
    with store.lock():
        plan = current(name, created)
        action(plan, planner.trip_number(plan, n))
        planner.save(plan)
    return plan


def choices(trip: Trip) -> dict[str, Any]:
    loose = cast(dict[str, Any], trip)
    return copy.deepcopy({**{k: loose[k] for k in CHOICES if k in loose}, "free": planner.free_directions(trip)})


def restore(plan: Plan, trip: Trip, before: dict[str, Any], after: dict[str, Any]) -> None:
    loose = cast(dict[str, Any], trip)
    now = choices(trip)
    if now["free"] != after["free"]:
        raise UsageError(f"No puedo deshacer el cambio del viaje {trip['n']}: ya tiene una compra abierta o pagada.")
    if now != after:
        raise UsageError(f"No puedo deshacer el cambio del viaje {trip['n']}: otro comando lo ha cambiado después.")
    for key in CHOICES:
        loose.pop(key, None)
    loose.update({k: copy.deepcopy(v) for k, v in before.items() if k != "free"})
    if any(before.get(k) != after.get(k) for k in CHOICES if k != "skip"):
        planner.choose(plan, trip)


def set_budget(name: str, created: str | None, cents: int) -> Plan:
    with store.lock():
        plan = current(name, created)
        plan["budget_cents"] = cents or None
        planner.save(plan)
    return plan


def merge_prices(fresh: Plan, trips: list[Trip]) -> Plan:
    with store.lock():
        plan = current(fresh["name"], fresh.get("created"))
        planner.update_cards(plan)
        if discounts.cards_of(plan) != discounts.cards_of(fresh):
            raise ReplacedError("Los descuentos han cambiado durante la búsqueda. Actualiza los precios otra vez.")
        for new in trips:
            trip = planner.trip_number(plan, new["n"])
            for direction in planner.free_directions(trip):
                checked = new["checks"][direction].get("iryo")
                if (checked["status"] if checked else None) != "not_checked":
                    trip["trains"][direction] = new["trains"][direction]
                    trip["checks"][direction] = new["checks"][direction]
                    continue
                kept = [t for t in trip["trains"][direction] if t["operator"] == "iryo"]
                trip["trains"][direction] = [t for t in new["trains"][direction] if t["operator"] != "iryo"] + kept
                trip["checks"][direction] = {**new["checks"][direction], **{
                    k: v for k, v in trip["checks"][direction].items() if k == "iryo"}}
            planner.choose(plan, trip)
        planner.save(plan)
    return plan


def fetch_prices(name: str, created: str | None, progress: Callable[[str], None]) -> Plan:
    with store.lock():
        plan = copy.deepcopy(current(name, created))
    today = parse_day("today").isoformat()
    trips = [t for t in plan["trips"] if not t["skip"] and any(known(t[d]) >= today for d in planner.free_directions(t))]
    if not trips:
        raise UsageError("No hay viajes sin comprar para actualizar.")
    planner.refresh(plan, trips, progress)
    for attempt in range(1, SAVE_TRIES + 1):
        try:
            return merge_prices(plan, trips)
        except UsageError as error:
            if attempt == SAVE_TRIES:
                raise UsageError(f"Los precios nuevos no se han guardado. {error.message}") from None
            time.sleep(SAVE_PAUSE)
    raise AssertionError


def toggle_skip(plan: Plan, trip: Trip) -> None:
    if not trip["skip"] and planner.is_locked(trip):
        raise UsageError(f"El viaje {trip['n']} tiene una compra abierta o pagada. No se puede saltar.")
    trip["skip"] = not trip["skip"]


def chosen_trains(trip: Trip) -> dict[str, Train | None]:
    return {d: planner.train_of(trip, d, key) for b in trip["bookings"] for d, key in b["trains"].items()}


def no_train_reason(plan: Plan, trip: Trip) -> str:
    reasons = [f"{planner.DIRECTION_WORDS[d]}: {why}" for d in planner.directions(trip)
               if (why := planner.problem(plan, trip, d))]
    return ". ".join(reasons) or "la vuelta sale antes de que llegue la ida"


def trip_price(trip: Trip) -> str:
    return euros(planner.total(trip), any(planner.is_estimated(trip, b) for b in trip["bookings"]))


def train_price(train: Train) -> str:
    return euros(train.cheapest.total_cents, train.estimated) if train.cheapest else "completo"


def train_name(train: Train) -> Text:
    name = Text().append(train_kind(train), COLOURS[train.operator])
    return name.append(service_suffix(train))


def state_text(trip: Trip) -> Text:
    if trip["skip"]:
        return Text("saltado")
    if not trip["bookings"]:
        return Text("sin tren", RED)
    states = dict.fromkeys(b["state"] for b in trip["bookings"])
    words = [Text(STATE_WORDS[s], STATE_COLOURS.get(s, "")) for s in states]
    return Text(", ").join(words if planner.is_complete(trip) else [*words, Text("incompleto", RED)])


def upcoming(trip: Trip) -> bool:
    today = parse_day("today").isoformat()
    return any(known(trip[d]) >= today for d in planner.free_directions(trip))


def attention(plan: Plan, trip: Trip) -> list[str]:
    if trip["skip"]:
        return []
    states = {b["state"] for b in trip["bookings"]}
    found = [words for words, yes in (("compra sin confirmar", states & {"opened", "unknown"}),
                                      ("compra no pagada", "failed" in states)) if yes]
    if not upcoming(trip):
        return found
    if not planner.is_complete(trip):
        found.append("falta un tren")
    if any(b["state"] not in planner.LOCKED and purchase.age(trip, b) for b in trip["bookings"]):
        found.append("precio de Iryo antiguo")
    if failed_checks(trip):
        found.append("consulta fallida")
    return found


def cheaper(plan: Plan, trip: Trip) -> tuple[int, Trip] | None:
    if trip["skip"] or not upcoming(trip) or not planner.is_complete(trip):
        return None
    other = copy.deepcopy(trip)
    other["pins"] = {}
    other["no_limit"] = []
    planner.choose({**plan, "prefer": "price"}, other)
    saving = known(planner.total(trip)) - (planner.total(other) or 0)
    return (saving, other) if saving > 0 and planner.is_complete(other) else None


def budget_text(plan: Plan) -> Text | None:
    if not (budget := plan.get("budget_cents")):
        return None
    active = [t for t in plan["trips"] if not t["skip"]]
    left = budget - sum(planner.total(t) or 0 for t in active)
    text = Text(f"Presupuesto {euros(budget)}: ")
    if left < 0:
        return text.append(f"te pasas {euros(-left)}", RED)
    if all(map(planner.is_complete, active)):
        return text.append(f"quedan {euros(left)}", "green")
    return text.append(f"quedan {euros(left)} para los viajes sin tren", "yellow")


def plan_totals(plan: Plan) -> str:
    active = [t for t in plan["trips"] if not t["skip"]]
    bookings = [(t, b) for t in active for b in t["bookings"]]
    missing = sum(not planner.is_complete(t) for t in active)
    end = "s" * (missing != 1)
    amount = euros(sum(b["total_cents"] for _, b in bookings), any(planner.is_estimated(t, b) for t, b in bookings))
    return (f"{'Subtotal' if missing else 'Total'} {amount} para {travellers_text(plan['adults'], *kids_of(plan))}, en {len(bookings)} pago{'s' * (len(bookings) != 1)}."
            + (f" {missing} viaje{end} sin tren o incompleto{end}." if missing else ""))


def route_text(plan: Plan) -> str:
    a, b = planner.stations(plan)
    return f"{title_name(a.name)} → {title_name(b.name)}"


def who_text(plan: Plan) -> str:
    cards = discounts.summary(discounts.cards_of(plan))
    limit = f"máx. {euros(plan['max_price_cents'])} por persona y trayecto" if plan["max_price_cents"] else ""
    arrive = f"llegada hasta las {plan['arrive_by']}" if plan.get("arrive_by") else ""
    return ", ".join(filter(None, (*([*plan["people"], *plan.get("kid_people", [])] or [travellers_text(plan["adults"], *kids_of(plan))]), cards, limit, arrive)))


class Table(DataTable):
    def __init__(self, id: str):
        super().__init__(id=id, cursor_type="row", zebra_stripes=False)

    def fill(self, columns: list[str], rows: list[tuple[str, list]], row_key: str | None = None) -> None:
        keys = [key for key, _ in rows]
        if row_key not in keys and self.is_valid_row_index(self.cursor_row):
            row_key = self.ordered_rows[self.cursor_row].key.value
        self.clear(columns=True)
        self.add_columns(*columns)
        for key, cells in rows:
            self.add_row(*cells, key=key)
        if row_key in keys:
            self.move_cursor(row=keys.index(row_key), animate=False)

    @property
    def selected(self) -> str | None:
        return self.ordered_rows[self.cursor_row].key.value if self.is_valid_row_index(self.cursor_row) else None


def direction_of(table: DataTable) -> Direction:
    return "back" if table.id == "back" else "out"


class OpenTable(Table):
    BINDINGS = [Binding("enter", "select_cursor", "Abrir")]


class ChooseTable(Table):
    BINDINGS = [Binding("enter", "select_cursor", "Elegir")]


class PlanApp(App[str | None]):
    ENABLE_COMMAND_PALETTE = False
    TITLE = "trenes"
    BINDINGS = [Binding("q", "leave", "Salir"), Binding("ctrl+q", "leave", show=False, priority=True),
                Binding("ctrl+c", "leave", show=False, priority=True)]
    CSS = """
    .title { text-style: bold; padding: 0 1; height: 1; }
    .text { padding: 0 1; height: auto; }
    .heading { text-style: bold; padding: 0 1; height: 1; color: $accent; }
    .status { padding: 0 1; height: auto; max-height: 4; }
    BudgetScreen { align: center middle; }
    #budget { width: 60; height: auto; border: solid $primary; background: $surface; padding: 1; }
    .status.error { color: $text-error; background: $error-muted; }
    #detail { min-height: 3; border-top: solid $primary; }
    Table { height: 1fr; }
    """

    def __init__(self, plan_name: str | None = None):
        super().__init__()
        self.plan_name = plan_name
        self.opened: Plan | None = None
        self.refreshing: str | None = None
        self.leaving = False
        self.status, self.failed = "", False
        self.undoable: list[tuple[str, str | None, int, dict[str, Any], dict[str, Any]]] = []

    @property
    def plan(self) -> Plan:
        return known(self.opened)

    def on_mount(self) -> None:
        self.push_screen(PlansScreen())
        if self.plan_name:
            self.open_plan(self.plan_name)

    def open_plan(self, name: str) -> None:
        try:
            self.opened = store.load_plan(name)
        except TrenesError as error:
            return self.say(error.message, True)
        self.say("")
        self.push_screen(PlanScreen())

    def say(self, text: str, failed: bool = False) -> None:
        self.status, self.failed = text, failed
        for screen in self.screen_stack:
            if isinstance(screen, BaseScreen) and screen.is_mounted:
                screen.show_status()

    def show_plan(self, plan: Plan) -> None:
        if self.opened and self.opened["name"] == plan["name"]:
            self.opened = plan
            for screen in self.screen_stack:
                if isinstance(screen, BaseScreen) and screen.is_mounted:
                    screen.draw()

    def edit(self, n: int, action: Callable[[Plan, Trip], None], done: Callable[[Trip], str]) -> None:
        name, created = self.plan["name"], self.plan.get("created")
        before: dict[str, Any] = {}

        def recorded(plan: Plan, trip: Trip) -> None:
            before.update(choices(trip))
            action(plan, trip)

        try:
            plan = change(name, created, n, recorded)
        except TrenesError as error:
            return self.say(error.message, True)
        after = choices(planner.trip_number(plan, n))
        if after != before:
            self.undoable.append((name, created, n, before, after))
        self.show_plan(plan)
        self.say(done(planner.trip_number(plan, n)))

    def skip_trip(self, n: int) -> None:
        self.edit(n, toggle_skip, lambda trip: f"Viaje {n} {'saltado' if trip['skip'] else 'recuperado'}.")

    def undo(self) -> None:
        mine = [x for x in self.undoable if x[:2] == (self.plan["name"], self.plan.get("created"))]
        if not mine:
            return self.say("No hay cambios para deshacer.")
        name, created, n, before, after = mine[-1]
        try:
            plan = change(name, created, n, lambda plan, trip: restore(plan, trip, before, after))
        except store.BusyError as error:
            return self.say(error.message, True)
        except TrenesError as error:
            self.undoable.remove(mine[-1])
            return self.say(error.message, True)
        self.undoable.remove(mine[-1])
        self.show_plan(plan)
        self.say(f"Viaje {n}: cambio deshecho.")

    def save_budget(self, cents: int | None) -> None:
        if cents is None:
            return
        try:
            self.show_plan(set_budget(self.plan["name"], self.plan.get("created"), cents))
        except TrenesError as error:
            return self.say(error.message, True)
        self.say(f"Presupuesto: {euros(cents)}." if cents else "Presupuesto quitado.")

    @work(exclusive=False)
    async def refresh_prices(self) -> None:
        if self.refreshing:
            return self.say(f"Ya se están buscando los precios de {self.refreshing}.")
        name, created = self.plan["name"], self.plan.get("created")
        self.refreshing = name
        self.say(f"Buscando precios de {name}. Puedes seguir usando el plan.")
        loop = asyncio.get_running_loop()

        def progress(text: str) -> None:
            loop.call_soon_threadsafe(self.say, f"Buscando precios de {name}: consultado {text}.")

        try:
            plan = await asyncio.to_thread(fetch_prices, name, created, progress)
        except TrenesError as error:
            self.say(error.message, True)
        except Exception as error:
            self.say(f"No se han podido actualizar los precios: {type(error).__name__}: {error}", True)
        else:
            self.show_plan(plan)
            try:
                history.record_plan(plan)
            except TrenesError as error:
                return self.say(f"Precios actualizados, pero no he guardado el historial: {error.message}", True)
            failures = sum(bool(failed_checks(t)) for t in plan["trips"] if not t["skip"])
            note = f" Hay consultas fallidas en {failures} viaje{'s' * (failures != 1)}." if failures else ""
            self.say(f"Precios de {name} actualizados.{note}", bool(failures))
        finally:
            self.refreshing = None
            self.leaving = False

    def action_leave(self) -> None:
        if self.refreshing and not self.leaving:
            self.leaving = True
            return self.say("Hay una búsqueda de precios en marcha. Pulsa q otra vez para salir. "
                            "La terminal queda libre cuando termine la búsqueda.")
        self.exit()


def failed_checks(trip: Trip) -> list[str]:
    return [note for note in planner.gaps(trip) if "sin consultar" not in note]


class BaseScreen(Screen[None]):
    app: PlanApp

    def on_mount(self) -> None:
        self.draw()
        self.show_status()

    def on_resize(self, event: Resize) -> None:
        self.call_after_refresh(self.draw)

    def show_status(self) -> None:
        for item in self.query(".status").results(Static):
            item.update(Text(self.app.status))
            item.display = bool(self.app.status)
            item.set_class(self.app.failed, "error")

    def draw(self) -> None:
        raise NotImplementedError

    def action_back(self) -> None:
        if not self.app.refreshing:
            self.app.say("")
        self.app.pop_screen()


class BudgetScreen(ModalScreen[int | None]):
    BINDINGS = [Binding("escape", "cancel", "Cancelar")]

    def __init__(self, cents: int | None):
        super().__init__()
        self.cents = cents

    def compose(self) -> ComposeResult:
        with Vertical(id="budget"):
            yield Static("Euros para todo el plan y todos los viajeros. Vacío o 0 lo quita.", id="question")
            yield Input(f"{self.cents / 100:.2f}".replace(".", ",") if self.cents else "")

    @on(Input.Submitted)
    def finish(self, event: Input.Submitted) -> None:
        text = event.value.replace("€", "").strip() or "0"
        if not re.fullmatch(r"\d{1,6}([.,]\d{1,2})?", text):
            return self.query_one("#question", Static).update(Text("Escribe una cantidad, por ejemplo 250.", RED))
        self.dismiss(round(float(text.replace(",", ".")) * 100))

    def action_cancel(self) -> None:
        self.dismiss(None)


class PlansScreen(BaseScreen):
    BINDINGS = [Binding("n", "search", "Buscar"), Binding("slash", "search", show=False)]

    def action_search(self) -> None:
        from trenes import tui_search

        tui_search.open_search(self.app)

    def compose(self) -> ComposeResult:
        yield Static("Planes guardados", classes="title")
        yield OpenTable("plans")
        yield Static(id="empty", classes="text")
        yield Static(classes="status")
        yield Footer()

    def on_screen_resume(self) -> None:
        self.draw()

    def draw(self) -> None:
        rows = []
        for name in store.plan_names():
            try:
                plan = store.load_plan(name)
                active = [t for t in plan["trips"] if not t["skip"]]
                paid = sum(bool(t["bookings"]) and all(b["state"] == "paid" for b in t["bookings"]) for t in active)
                cells = [name, route_text(plan), Text(str(len(active)), justify="right"),
                         Text(str(paid), justify="right")]
            except TrenesError as error:
                cells = [name, Text(error.message, RED), "", ""]
            rows.append((name, [Text(c) if isinstance(c, str) else c for c in cells]))
        self.query_one(Table).fill(["Plan", "Ruta", "Viajes", "Pagados"], rows)
        self.query_one(Table).display = bool(rows)
        self.query_one("#empty", Static).update("" if rows else Text("No hay planes. Pulsa n para buscar trenes y guardar uno."))

    @on(DataTable.RowSelected)
    def open(self, event: DataTable.RowSelected) -> None:
        self.app.open_plan(known(event.row_key.value))


class PlanScreen(BaseScreen):
    BINDINGS = [Binding("s", "skip", "Saltar"), Binding("r", "refresh", "Precios"), Binding("c", "cheaper", "Más barato"),
                Binding("u", "undo", "Deshacer"), Binding("b", "budget", "Presupuesto", show=False),
                Binding("n", "next", "Siguiente aviso", show=False), Binding("p", "buy", "Comprar"),
                Binding("escape", "back", "Planes", show=False)]

    def compose(self) -> ComposeResult:
        yield Static(id="title", classes="title")
        yield Static(id="who", classes="text")
        yield OpenTable("trips")
        yield Static(id="detail", classes="text")
        yield Static(id="totals", classes="text")
        yield Static(classes="status")
        yield Footer()

    def train_cell(self, trip: Trip, direction: Direction, train: Train | None, wide: bool) -> Text:
        day = date.fromisoformat(known(trip[direction]))
        cell = Text(f"{f'{day.day} {day_text(day).split()[2]}':<7}")
        train = train or planner.best_single(self.app.plan, trip, direction)
        if not train:
            cell.append(planner.problem(self.app.plan, trip, direction) or "sin tren", RED)
        else:
            cell.append(f"{train_times(train) if wide else f'{train.leaves:%H:%M}'} ")
            cell.append_text(train_name(train) if wide else Text(train.operator, COLOURS[train.operator]))
            if wide:
                cell.append(f" {train_price(train)}")
        if direction in trip["pins"]:
            cell.append(" fijo", "bold")
        if not wide:
            cell.truncate(24, overflow="ellipsis")
        return cell

    def draw(self) -> None:
        plan, wide = self.app.plan, self.app.size.width >= WIDE
        round_trip = any(t["back"] for t in plan["trips"])
        ways: tuple[Direction, ...] = ("out", "back") if round_trip else ("out",)
        columns = ["#"]
        for d in ways:
            weekdays = {day_text(date.fromisoformat(known(t[d]))).split()[0] for t in plan["trips"] if t[d]}
            columns.append(planner.DIRECTION_WORDS[d].capitalize()
                           + (f" ({weekdays.pop()})" if len(weekdays) == 1 else ""))
        rows = []
        for trip in plan["trips"]:
            chosen = chosen_trains(trip)
            alert = attention(plan, trip)
            cells = [Text(f"{trip['n']}{' !' if alert else ''}", "yellow" if alert else ""), *(self.train_cell(trip, d, chosen.get(d), wide) if trip[d] else Text("")
                                             for d in ways),
                     Text(trip_price(trip), justify="right"), state_text(trip)]
            if trip["skip"]:
                cells = [Text(c.plain, "dim", justify=c.justify) for c in cells]
            rows.append((str(trip["n"]), cells))
        self.query_one("#title", Static).update(Text(f"{plan['name']}: {route_text(plan)}"))
        self.query_one("#who", Static).update(
            Text(who_text(plan)).append("" if plan.get("budget_cents") else ". Pulsa b para poner un presupuesto.", "dim"))
        self.query_one(Table).fill([*columns, "Total", "Estado"], rows)
        guess = any(planner.is_estimated(t, b) for t in plan["trips"] if not t["skip"] for b in t["bookings"])
        totals = Text(plan_totals(plan), "bold")
        if budget := budget_text(plan):
            totals.append("\n").append_text(budget).append(" (b: cambiar)", "not bold")
        if alerts := [str(t["n"]) for t in plan["trips"] if attention(plan, t)]:
            totals.append(f"\nRevisa {'el viaje' if len(alerts) == 1 else 'los viajes'} {', '.join(alerts)}. "
                          "Pulsa n para ir al siguiente.", "yellow")
        if guess:
            totals.append("\n≈ Precio calculado. El precio final está en la web.", "not bold")
        if any("iryo" in n and "sin consultar" in n for t in plan["trips"] if not t["skip"] and not planner.is_locked(t)
               for n in planner.gaps(t)):
            totals.append(f"\nFaltan los precios de Iryo: trenes iryo {plan['name']}", "not bold")
        totals.append(f"\nPulsa p para comprar: trenes comprar {plan['name']}", "not bold")
        self.query_one("#totals", Static).update(totals)
        self.draw_detail()

    @on(DataTable.RowHighlighted)
    def draw_detail(self) -> None:
        if not (selected := self.query_one(Table).selected):
            return
        plan = self.app.plan
        trip = planner.trip_number(plan, int(selected))
        chosen, lines = chosen_trains(trip), []
        for d in planner.directions(trip):
            train = chosen.get(d) or planner.best_single(plan, trip, d)
            line = Text(f"{planner.DIRECTION_WORDS[d].capitalize():<7}{day_text(date.fromisoformat(known(trip[d])))}  ")
            if train:
                line.append(f"{train_times(train)} ").append_text(train_name(train))
                line.append(f" {changes_text(train)} {train_price(train)}")
            else:
                line.append(planner.problem(plan, trip, d) or "sin tren", RED)
            if d in trip["pins"]:
                line.append(" fijado", "bold")
            lines.append(line)
        if trip["bookings"]:
            codes = [f"{b['operator']} {STATE_WORDS[b['state']]}" + (f" {b['locator']}" if b["locator"] else "")
                     for b in trip["bookings"]]
            lines.append(Text(f"{len(codes)} pago{'s' * (len(codes) != 1)}: {', '.join(codes)}"))
        if not planner.is_complete(trip) and not any(planner.problem(plan, trip, d) for d in planner.directions(trip)):
            lines.append(Text(f"Falta un tren: {no_train_reason(plan, trip)}.", RED))
        if alert := [a for a in attention(plan, trip) if a not in ("falta un tren", "consulta fallida")]:
            lines.append(Text(f"Revisa: {', '.join(alert)}.", "yellow"))
        if found := cheaper(plan, trip):
            saving, other = found
            names = ", ".join(f"{planner.DIRECTION_WORDS[d]} {t.operator} {t.leaves:%H:%M}" for d in planner.free_directions(trip)
                              if (t := chosen_trains(other).get(d)))
            lines.append(Text(f"Puedes ahorrar {euros(saving)}: {names}. Pulsa c para cambiar.", "green"))
        if notes := failed_checks(trip):
            lines.append(Text(", ".join(notes), "yellow"))
        self.query_one("#detail", Static).update(Text("\n").join(lines))

    @on(DataTable.RowSelected)
    def open(self, event: DataTable.RowSelected) -> None:
        if not self.app.refreshing:
            self.app.say("")
        self.app.push_screen(TrainsScreen(int(known(event.row_key.value))))

    def action_skip(self) -> None:
        if selected := self.query_one(Table).selected:
            self.app.skip_trip(int(selected))

    def action_cheaper(self) -> None:
        if not (selected := self.query_one(Table).selected):
            return
        n = int(selected)
        saved = []

        def action(plan: Plan, trip: Trip) -> None:
            if not (found := cheaper(plan, trip)):
                raise UsageError(f"No hay otra opción más barata para el viaje {n}.")
            saving, other = found
            keys = {d: key for b in other["bookings"] for d, key in b["trains"].items()}
            for d in planner.free_directions(trip):
                planner.pin(plan, trip, d, keys[d])
            planner.choose(plan, trip)
            saved.append(saving)

        self.app.edit(n, action, lambda trip: f"Viaje {n}: ahorras {euros(saved[0])}. Pulsa u para deshacer.")

    def action_undo(self) -> None:
        self.app.undo()

    def action_budget(self) -> None:
        self.app.push_screen(BudgetScreen(self.app.plan.get("budget_cents")), self.app.save_budget)

    def action_next(self) -> None:
        table, trips = self.query_one(Table), self.app.plan["trips"]
        rows = [i for i, t in enumerate(trips) if attention(self.app.plan, t)]
        if not rows:
            return self.app.say("Ningún viaje necesita revisión.")
        table.move_cursor(row=next((i for i in rows if i > table.cursor_row), rows[0]))

    def action_refresh(self) -> None:
        self.app.refresh_prices()

    def action_buy(self) -> None:
        if self.app.refreshing:
            return self.app.say("Espera a que termine la búsqueda de precios.")
        self.app.exit(self.app.plan["name"])


class TrainsScreen(BaseScreen):
    BINDINGS = [Binding("tab", "app.focus_next", "Ida/vuelta"), Binding("a", "auto", "Auto"),
                Binding("m", "over_limit", "Sin máx."), Binding("u", "undo", "Deshacer", show=False), Binding("r", "refresh", "Precios"),
                Binding("escape", "back", "Volver")]

    def __init__(self, n: int):
        super().__init__()
        self.n = n
        self.started = False

    def compose(self) -> ComposeResult:
        yield Static(id="title", classes="title")
        for direction in planner.directions(planner.trip_number(self.app.plan, self.n)):
            yield Static(id=f"heading-{direction}", classes="heading")
            yield ChooseTable(direction)
        yield Static(id="detail", classes="text")
        yield Static(classes="status")
        yield Footer()

    @property
    def trip(self) -> Trip:
        return planner.trip_number(self.app.plan, self.n)

    def trains(self, direction: Direction, keep: str | None) -> list[Train]:
        everything = [Train.from_dict(t) for t in self.trip["trains"][direction]]
        wanted = {t.key for t in useful(everything)} | {keep}
        return sorted((t for t in everything if t.key in wanted), key=lambda t: t.leaves)

    def draw(self) -> None:
        trip = self.trip
        title = Text(f"{self.app.plan['name']}, viaje {self.n}: {trip_price(trip)}, ").append_text(state_text(trip))
        self.query_one("#title", Static).update(title)
        chosen, wide = chosen_trains(trip), self.app.size.width >= WIDE
        for direction in planner.directions(trip):
            pin = trip["pins"].get(direction)
            current_key = train.key if (train := chosen.get(direction)) else pin
            trains = self.trains(direction, current_key)
            priced = [t for t in trains if t.cheapest]
            low = min((t.cents for t in priced), default=None)
            quick = min((t.minutes for t in priced), default=None)
            rows = []
            for t in trains:
                marks = [word for word, yes in (
                    ("fijado", t.key == pin), ("elegido", t.key == current_key != pin),
                    ("barato", t.cheapest and t.cheapest.total_cents == low),
                    ("rápido", t.cheapest and t.minutes == quick),
                    ("> máximo", t.cheapest and planner.above_limit(self.app.plan, None, direction, t)),
                    ("no cumple", planner.rejection(self.app.plan, trip, direction, t))) if yes]
                name = train_name(t)
                if not wide:
                    name.truncate(16, overflow="ellipsis")
                stops = f" {changes_text(t) if wide else f'{t.changes} tr.'}" if t.changes else ""
                cells = [Text("●" if t.key == current_key else " "), Text(train_times(t)),
                         Text(duration(t) + stops), name,
                         Text(train_price(t), justify="right"), Text(", ".join(marks))]
                if not t.cheapest:
                    cells = [Text(c.plain, "dim", justify=c.justify) for c in cells]
                elif t.key == current_key:
                    for cell in cells:
                        cell.stylize("bold")
                rows.append((t.key, cells))
            table = self.query_one(f"#{direction}", Table)
            table.fill(["", "Horario", "Dura", "Tren", "Precio", ""], rows, None if self.started else current_key)
            day = day_text(date.fromisoformat(known(trip[direction])), True)
            heading = f"{planner.DIRECTION_WORDS[direction].capitalize()}, {day}"
            why = planner.problem(self.app.plan, trip, direction)
            if why and pin:
                why += ". Pulsa a para elegir otro"
            self.query_one(f"#heading-{direction}", Static).update(
                Text(heading).append(f": {why}" if why else "", RED))
        self.started = True
        self.draw_detail()

    @on(DataTable.RowHighlighted)
    def draw_detail(self) -> None:
        table = self.active
        train = planner.train_of(self.trip, direction_of(table), table.selected) if table.selected else None
        text = Text("Sin trenes.")
        if train:
            text = train_name(train).append(f", {short_name(train.origin)} → {short_name(train.destination)}, "
                                            f"{duration(train)}, {changes_text(train)}\n{train_price(train)}")
            if train.cheapest:
                text.append(f" en total, tarifa {train.cheapest.name}")
                now = chosen_trains(self.trip).get(direction_of(table))
                if now and now.cheapest and now.key != train.key:
                    gap = train.cheapest.total_cents - now.cheapest.total_cents
                    text.append(f". {f'{euros(abs(gap))} {"más" if gap > 0 else "menos"}' if gap else 'Cuesta igual'} "
                                "que el elegido", "green" if gap < 0 else "")
            if train.estimated:
                text.append(". ≈ Descuento calculado")
        self.query_one("#detail", Static).update(text)

    def on_descendant_focus(self) -> None:
        self.draw_detail()

    @property
    def active(self) -> Table:
        return self.focused if isinstance(self.focused, Table) else self.query(Table).first(Table)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        return action != "over_limit" or self.app.plan["max_price_cents"] is not None

    def pin(self, direction: Direction, service: str, no_limit: bool = False) -> None:
        def action(plan: Plan, trip: Trip) -> None:
            train = planner.train_of(trip, direction, service)
            if train and train.cheapest and not no_limit and direction in planner.free_directions(trip) \
                    and not planner.rejection(plan, trip, direction, train) \
                    and planner.above_limit(plan, None, direction, train):
                raise UsageError(f"Ese tren cuesta {train_price(train)} y supera el máximo. Pulsa m para aceptarlo.")
            planner.pin(plan, trip, direction, service, no_limit)
            planner.choose(plan, trip)

        def done(trip: Trip) -> str:
            word = planner.DIRECTION_WORDS[direction].capitalize()
            train = chosen_trains(trip).get(direction)
            if not train:
                return f"{word} cambiada. Falta un tren: {no_train_reason(self.app.plan, trip)}."
            return f"{word} {'automática' if service == 'auto' else 'fijada'}: {train_times(train)} {train.operator}. Pulsa u para deshacer."

        self.app.edit(self.n, action, done)

    @on(DataTable.RowSelected)
    def choose(self, event: DataTable.RowSelected) -> None:
        self.pin(direction_of(event.data_table), known(event.row_key.value))

    def action_over_limit(self) -> None:
        if selected := self.active.selected:
            self.pin(direction_of(self.active), selected, True)

    def action_undo(self) -> None:
        self.app.undo()

    def action_auto(self) -> None:
        self.pin(direction_of(self.active), "auto")

    def action_refresh(self) -> None:
        self.app.refresh_prices()


def run(plan_name: str | None = None) -> str | None:
    if plan_name:
        store.load_plan(plan_name)
    return PlanApp(plan_name).run()
