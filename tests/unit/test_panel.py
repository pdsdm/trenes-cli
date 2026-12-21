import io

from rich.console import Console

from trenes.cli.panel import Panel
from trenes.planning import planner


def console(terminal: bool) -> tuple[Console, io.StringIO]:
    buffer = io.StringIO()
    return Console(file=buffer, force_terminal=terminal, color_system=None, width=120, highlight=False), buffer


def test_silent_without_terminal():
    shell, buffer = console(False)
    panel = Panel(shell)
    panel.start(["renfe", "ouigo"])
    panel("Renfe 2027-02-05")
    panel.fail("ouigo", "no responde")
    panel.finish()
    assert buffer.getvalue() == ""
    assert panel.live is None


def test_summary_counts_and_errors():
    shell, buffer = console(True)
    panel = Panel(shell)
    panel.start(["renfe", "ouigo", "iryo"])
    panel("Renfe 2027-02-05")
    panel("Renfe 2027-02-06")
    panel("Ouigo 2027-02-05")
    panel.fail("iryo", "Iryo rechazó la consulta.")
    panel.finish()
    text = buffer.getvalue()
    assert "✓ Renfe 2 consultas" in text
    assert "✓ Ouigo 1 consulta," in text
    assert "✗ Iryo Iryo rechazó la consulta." in text
    assert panel.live is None


def test_second_start_while_running_is_ignored():
    shell, _ = console(True)
    panel = Panel(shell)
    panel.start(["renfe"])
    panel.start(["ouigo"])
    assert list(panel.lines) == ["renfe"]
    panel.finish()


def test_notify_ignores_plain_callbacks():
    seen = []
    planner.notify(seen.append, "start", ["renfe"])
    planner.notify(seen.append, "fail", "renfe", "x")
    assert seen == []
