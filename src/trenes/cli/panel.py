import threading
import time

from rich.console import Console, Group
from rich.live import Live
from rich.markup import escape
from rich.spinner import Spinner
from rich.text import Text

SHORT = 60


def plural(count: int) -> str:
    return f"{count} consulta{'s' * (count != 1)}"


def colour_of(name: str) -> str:
    from .display import COLOURS

    return COLOURS.get(name, "white")


class Line:
    def __init__(self, name: str) -> None:
        self.spinner = Spinner("dots", style=colour_of(name))
        self.started = time.monotonic()
        self.done = 0
        self.error: str | None = None
        self.ended: float | None = None

    def seconds(self) -> float:
        return (self.ended or time.monotonic()) - self.started


class Panel:
    def __init__(self, console: Console) -> None:
        self.console = console
        self.lines: dict[str, Line] = {}
        self.live: Live | None = None
        self.lock = threading.RLock()

    def __call__(self, text: str) -> None:
        name = text.split(" ", 1)[0].lower()
        with self.lock:
            line = self.lines.get(name)
            if line:
                line.done += 1

    def start(self, operators: list[str]) -> None:
        if not self.console.is_terminal:
            return
        with self.lock:
            if self.live:
                return
            self.lines = {o: Line(o) for o in operators}
            self.live = Live(console=self.console, transient=True, refresh_per_second=12, get_renderable=self.render)
            self.live.start()

    def fail(self, operator: str, message: str) -> None:
        with self.lock:
            line = self.lines.get(operator)
            if line and not line.error:
                line.error = message if len(message) <= SHORT else message[:SHORT - 1] + "…"
                line.ended = time.monotonic()

    def finish(self) -> None:
        with self.lock:
            live, self.live = self.live, None
            if not live:
                return
            now = time.monotonic()
            for line in self.lines.values():
                line.ended = line.ended or now
            summary = self.summary()
            self.lines = {}
        live.stop()
        self.console.print(summary)

    def render(self) -> Group:
        with self.lock:
            return Group(*(self.row(name, line) for name, line in self.lines.items()))

    def row(self, name: str, line: Line) -> Text | Spinner:
        label = f"[{colour_of(name)}]{name.capitalize()}[/]"
        count = plural(line.done)
        line.spinner.update(text=Text.from_markup(f"{label} [dim]{count}, {line.seconds():.0f} s[/]"))
        return line.spinner

    def summary(self) -> Text:
        parts = []
        for name, line in self.lines.items():
            colour = colour_of(name)
            label = f"[{colour}]{name.capitalize()}[/]"
            if line.error:
                parts.append(f"[red]✗[/] {label} [red]{escape(line.error)}[/]")
            else:
                parts.append(f"[green]✓[/] {label} [dim]{plural(line.done)}, {line.seconds():.1f} s[/]")
        return Text.from_markup("  ".join(parts))
