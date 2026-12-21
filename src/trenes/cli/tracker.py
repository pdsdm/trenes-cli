from collections.abc import Callable

from rich.console import Console, Group, RenderableType
from rich.live import Live
from rich.markup import escape
from rich.spinner import Spinner
from rich.text import Text

READY = "Listo para pagar en Chrome."
CHECK = "Termina la compra en Chrome. Revisa los pasos marcados."
LATE = "Ha pasado mucho tiempo. Termina la compra en Chrome."


class Tracker:
    def __init__(self, operator: str, steps: tuple[str, ...], console: Console, live: bool | None = None):
        self.operator, self.steps, self.console = operator, steps, console
        self.live = console.is_terminal if live is None else live
        self.current: str | None = None
        self.done: set[str] = set()
        self.failed: dict[str, str] = {}
        self.ended: str | None = None
        self.view: Live | None = None
        self.spinner = Spinner("dots", style="cyan")

    def __enter__(self) -> "Tracker":
        if self.live:
            self.view = Live(self, console=self.console, refresh_per_second=12, transient=False)
            self.view.start()
        return self

    def __exit__(self, *exc: object) -> None:
        if self.view:
            self.view.stop()
            self.view = None

    def say(self, text: str) -> None:
        self.console.print(f"  {escape(text)}")

    def step(self, key: str) -> None:
        if key not in self.steps or key == self.current:
            return
        if self.current:
            self.done.add(self.current)
        self.done.update(self.steps[:self.steps.index(key)])
        self.done -= set(self.failed)
        self.current = key
        if not self.live:
            self.console.print(f"  Paso: {key}")

    def fail(self, reason: str) -> None:
        if self.current:
            self.failed[self.current] = reason

    def finish(self, ok: bool) -> None:
        if ok:
            self.done.update(self.steps)
            self.done -= set(self.failed)
        self.current = None
        self.ended = (READY if not self.failed else CHECK) if ok else LATE
        if not self.live:
            self.console.print(f"  {self.ended}")

    def event(self, kind: str, value: str) -> None:
        if kind == "step":
            self.step(value)
        elif kind == "fail":
            self.fail(value)
        elif kind == "done":
            self.finish(True)
        elif kind == "timeout":
            self.finish(False)

    def mark(self, key: str) -> Text:
        if key in self.failed:
            return Text(f"✗ {key}", style="bold red")
        if key in self.done:
            return Text(f"✓ {key}", style="green")
        if key == self.current:
            frame = self.spinner.render(self.console.get_time())
            return Text.assemble((frame if isinstance(frame, Text) else Text("…")), (f" {key}", "bold"))
        return Text(f"○ {key}", style="dim")

    def line(self) -> Text:
        parts = [Text(self.operator.capitalize(), style="bold")]
        for key in self.steps:
            parts += [Text(" · ", style="dim"), self.mark(key)]
        return Text.assemble(*parts)

    def __rich__(self) -> RenderableType:
        rows: list[RenderableType] = [Text("  ").append_text(self.line())]
        for key, reason in self.failed.items():
            rows.append(Text(f"    {key}: {reason}", style="red"))
        if self.ended:
            rows.append(Text(f"  {self.ended}", style="bold green" if not self.failed and self.ended == READY else "bold yellow"))
        return Group(*rows)

    def callbacks(self) -> tuple[Callable[[str], None], Callable[[str, str], None]]:
        return self.say, self.event
