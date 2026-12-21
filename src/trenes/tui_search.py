import asyncio
from datetime import date
from typing import Any

from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import DataTable, Footer, Input, LoadingIndicator, Static

from trenes.core.errors import TrenesError, UsageError
from trenes.core.models import OPERATORS, Train, known, useful
from trenes.core.plans import Direction
from trenes.core.schedule import Rule, Window, day_text, parse_day
from trenes.core.stations import Station, find, resolve, title_name
from trenes.formatting import changes_text, duration, train_times
from trenes.planning import planner
from trenes.storage import history, store
from trenes.tui import RED, BaseScreen, Table, train_name, train_price

MAX_ADULTS = 9


class NameScreen(ModalScreen[str | None]):
    BINDINGS = [Binding("escape", "cancel", "Cancelar")]

    def __init__(self, name: str):
        super().__init__()
        self.initial = name

    def compose(self) -> ComposeResult:
        with Vertical(id="budget"):
            yield Static("Nombre del plan.", id="question")
            yield Input(self.initial)

    @on(Input.Submitted)
    def finish(self, event: Input.Submitted) -> None:
        try:
            self.dismiss(store.check_name(event.value.strip()))
        except TrenesError as error:
            self.query_one("#question", Static).update(Text(error.message, RED))

    def action_cancel(self) -> None:
        self.dismiss(None)


class Search:
    def __init__(self, origin: Station, destination: Station, first: date, last: date | None, adults: int):
        self.origin, self.destination, self.first, self.last, self.adults = origin, destination, first, last, adults
        self.found: planner.Found = {"out": [], "back": []}

    def request(self) -> planner.Request:
        return planner.Request(self.origin, self.destination, self.first, self.last, Window(), Window(),
                               [None] * self.adults)

    @property
    def directions(self) -> list[Direction]:
        return ["out", "back"] if self.last else ["out"]


def read_adults(text: str) -> int:
    if not text.strip().isdigit() or not 1 <= int(text) <= MAX_ADULTS:
        raise UsageError(f"Los adultos son un número de 1 a {MAX_ADULTS}.")
    return int(text)


def read_search(origin: str, destination: str, day: str, back: str, adults: str) -> Search:
    if not origin.strip() or not destination.strip():
        raise UsageError("Escribe el origen y el destino.")
    if not day.strip():
        raise UsageError("Falta la fecha. Por ejemplo: viernes")
    a, b = resolve(origin.strip()), resolve(destination.strip())
    if a == b:
        raise UsageError("El origen y el destino son iguales.")
    first = parse_day(day.strip().lower())
    last = parse_day(back.strip().lower()) if back.strip() else None
    if first < parse_day("hoy"):
        raise UsageError(f"La fecha {day_text(first, True)} ya ha pasado.")
    if last and last < first:
        raise UsageError("La vuelta es anterior a la ida.")
    return Search(a, b, first, last, read_adults(adults or "1"))


def marks(trains: list[Train]) -> dict[str, str]:
    priced = [t for t in trains if t.cheapest]
    low = min((t.cents for t in priced), default=None)
    quick = min((t.minutes for t in priced), default=None)
    result = {}
    for t in trains:
        words = [word for word, yes in (("barato", t.cheapest and t.cents == low),
                                        ("rápido", t.cheapest and t.minutes == quick)) if yes]
        result[t.key] = ", ".join(words)
    return result


class SearchScreen(BaseScreen):
    BINDINGS = [Binding("ctrl+r", "search", "Buscar", priority=True), Binding("g", "save", "Guardar plan"),
                Binding("escape", "back", "Planes")]
    CSS = """
    SearchScreen .field { height: 1; margin: 0 1; }
    SearchScreen .label { width: 9; height: 1; }
    SearchScreen Input { width: 1fr; }
    SearchScreen #suggest { color: $text-muted; }
    SearchScreen LoadingIndicator { height: 1; display: none; }
    SearchScreen.busy LoadingIndicator { display: block; }
    SearchScreen .heading { margin-top: 1; }
    """

    def __init__(self) -> None:
        super().__init__()
        self.search: Search | None = None
        self.searching = False

    def compose(self) -> ComposeResult:
        yield Static("Buscar trenes", classes="title")
        for key, label, hint in (("origin", "Origen", "Madrid"), ("destination", "Destino", "Barcelona"),
                                 ("day", "Ida", "viernes, 5/2 o 2027-02-05"),
                                 ("back", "Vuelta", "opcional"), ("adults", "Adultos", "1")):
            with Horizontal(classes="field"):
                yield Static(label, classes="label")
                yield Input(id=f"in-{key}", placeholder=hint, compact=True)
        yield Static(id="suggest", classes="text")
        yield LoadingIndicator()
        yield Static(id="heading-out", classes="heading")
        yield Table("out")
        yield Static(id="heading-back", classes="heading")
        yield Table("back")
        yield Static(id="detail", classes="text")
        yield Static(classes="status")
        yield Footer()

    def on_mount(self) -> None:
        super().on_mount()
        self.query_one("#in-origin", Input).focus()
        for table in self.query(Table):
            table.display = False
        self.query_one("#heading-out").display = False
        self.query_one("#heading-back").display = False
        self.query_one("#suggest", Static).update(
            Text("Enter pasa al siguiente campo y busca en el último. Ctrl+R busca ya."))

    def draw(self) -> None:
        if self.search:
            self.show_results()

    @on(Input.Changed)
    def suggest(self, event: Input.Changed) -> None:
        if event.input.id not in ("in-origin", "in-destination") or not event.value.strip():
            return
        names = [title_name(s.name) for s in find(event.value.strip(), 5)]
        self.query_one("#suggest", Static).update(
            Text(f"Estaciones: {'; '.join(names)}" if names else "Ninguna estación coincide.", "dim"))

    @on(Input.Submitted)
    def advance(self, event: Input.Submitted) -> None:
        if event.input.id == "in-adults":
            return self.action_search()
        self.focus_next()

    def action_search(self) -> None:
        if self.searching:
            return self.app.say("Ya se está buscando.")
        values = [self.query_one(f"#in-{k}", Input).value for k in ("origin", "destination", "day", "back", "adults")]
        try:
            search = read_search(*values)
        except TrenesError as error:
            return self.app.say(error.message, True)
        self.run_search(search)

    @work(exclusive=True)
    async def run_search(self, search: Search) -> None:
        self.searching = True
        self.add_class("busy")
        self.app.say("Buscando trenes…")
        loop = asyncio.get_running_loop()

        def progress(text: str) -> None:
            loop.call_soon_threadsafe(self.app.say, f"Buscando trenes: consultado {text}.")

        try:
            found = await asyncio.to_thread(planner.search, [search.request()], list(OPERATORS), progress, False)
        except TrenesError as error:
            return self.app.say(error.message, True)
        except Exception as error:
            return self.app.say(f"No se ha podido buscar: {type(error).__name__}: {error}", True)
        finally:
            self.searching = False
            self.remove_class("busy")
        search.found = found[0]
        self.search = search
        self.show_results()
        self.app.say("")
        self.query_one(Table).focus()

    def trains(self, direction: Direction) -> list[Train]:
        assert self.search
        trains = [t for r in self.search.found[direction] for t in r.trains]
        return sorted(useful(trains), key=lambda t: t.leaves)

    def show_results(self) -> None:
        search = known(self.search)
        a, b = search.origin, search.destination
        for direction in ("out", "back"):
            table = self.query_one(f"#{direction}", Table)
            heading = self.query_one(f"#heading-{direction}", Static)
            on_screen = direction in search.directions
            table.display = heading.display = on_screen
            if not on_screen:
                continue
            x, y = (a, b) if direction == "out" else (b, a)
            when = search.first if direction == "out" else known(search.last)
            trains = self.trains(direction)
            rows = []
            tags = marks(trains)
            for t in trains:
                cells = [Text(train_times(t)), Text(duration(t) + (f" {changes_text(t)}" if t.changes else "")),
                         train_name(t), Text(train_price(t), justify="right"), Text(tags[t.key])]
                rows.append((t.key, cells if t.cheapest else [Text(c.plain, "dim", justify=c.justify) for c in cells]))
            table.fill(["Horario", "Dura", "Tren", "Precio", ""], rows)
            why = "" if trains else ": sin trenes"
            self.query_one(f"#heading-{direction}", Static).update(
                Text(f"{title_name(x.name)} → {title_name(y.name)}, {day_text(when, True)}").append(why, RED))
        self.draw_detail()

    @on(DataTable.RowHighlighted)
    def draw_detail(self) -> None:
        if not self.search:
            return
        focused = self.focused
        table = focused if isinstance(focused, Table) else self.query_one("#out", Table)
        train = next((t for t in self.trains("back" if table.id == "back" else "out") if t.key == table.selected), None)
        text = Text("")
        if train:
            text = train_name(train).append(f", {duration(train)}, {changes_text(train)}\n{train_price(train)}")
            if train.cheapest:
                text.append(f" en total, tarifa {train.cheapest.name}")
        self.query_one("#detail", Static).update(text)

    def on_descendant_focus(self) -> None:
        self.draw_detail()

    def action_save(self) -> None:
        if not self.search:
            return self.app.say("Busca primero y elige un tren.")
        search = self.search
        default = f"{search.origin.code}-{search.destination.code}-{search.first:%Y-%m-%d}".replace(" ", "")
        self.app.push_screen(NameScreen(default), self.save)

    def picked(self) -> dict[Direction, str]:
        chosen: dict[Direction, str] = {}
        for direction in known(self.search).directions:
            if key := self.query_one(f"#{direction}", Table).selected:
                chosen[direction] = key
        return chosen

    def save(self, name: str | None) -> None:
        if not name or not self.search:
            return
        search, picked = self.search, self.picked()
        try:
            with store.lock():
                if store.existing_plan(name):
                    raise UsageError(f"El plan {name!r} ya existe. Elige otro nombre.")
                plan = planner.new_plan(name, search.origin, search.destination, Rule(search.first.weekday(), Window()),
                                        Rule(search.last.weekday(), Window()) if search.last else None,
                                        [(search.first, search.last)], [], [None] * search.adults, None, "price",
                                        list(OPERATORS))
                trip = plan["trips"][0]
                planner.apply_results(plan, trip, search.found)
                for direction, key in picked.items():
                    train = planner.train_of(trip, direction, key)
                    if train and train.cheapest:
                        planner.pin(plan, trip, direction, key)
                planner.choose(plan, trip)
                planner.save(plan)
        except TrenesError as error:
            return self.app.say(error.message, True)
        try:
            history.record_plan(plan)
        except TrenesError:
            pass
        self.app.pop_screen()
        self.app.open_plan(name)
        self.app.say(f"Plan {name} guardado.")


def open_search(app: Any) -> None:
    app.push_screen(SearchScreen())
