import io

from rich.console import Console

from trenes import checkout
from trenes.cli.tracker import CHECK, LATE, READY, Tracker

STEPS = ("viajeros", "extras", "carrito", "pago")


def tracker(live: bool = False) -> tuple[Tracker, io.StringIO]:
    buffer = io.StringIO()
    return Tracker("ouigo", STEPS, Console(file=buffer, width=100, force_terminal=live), live), buffer


def test_steps_move_forward_and_mark_previous_done():
    t, _ = tracker()
    t.event("step", "extras")
    assert t.current == "extras"
    assert t.done == {"viajeros"}
    t.event("step", "carrito")
    assert t.done == {"viajeros", "extras"}


def test_unknown_and_repeated_steps_are_ignored():
    t, buffer = tracker()
    t.event("step", "extras")
    t.event("step", "extras")
    t.event("step", "nada")
    assert buffer.getvalue().count("Paso:") == 1


def test_failed_step_stays_failed_with_reason():
    t, _ = tracker(True)
    t.event("step", "carrito")
    t.event("fail", "El carrito no coincide.")
    t.event("step", "pago")
    t.event("done", "")
    assert "carrito" in t.failed and "carrito" not in t.done
    assert t.ended == CHECK
    text = t.line().plain
    assert "✗ carrito" in text and "✓ pago" in text


def test_done_marks_everything_and_says_ready():
    t, _ = tracker()
    t.event("step", "pago")
    t.event("done", "")
    assert t.done == set(STEPS)
    assert t.ended == READY


def test_timeout_says_late():
    t, buffer = tracker()
    t.event("step", "extras")
    t.event("timeout", "")
    assert t.ended == LATE
    assert LATE in buffer.getvalue()


def test_plain_output_when_not_terminal():
    t, buffer = tracker()
    with t:
        t.say("Hola {x}")
        t.event("step", "viajeros")
        t.event("done", "")
    assert t.view is None
    assert buffer.getvalue().splitlines() == ["  Hola {x}", "  Paso: viajeros", f"  {READY}"]


def test_live_view_renders_line_and_reason():
    t, buffer = tracker(True)
    with t:
        t.event("step", "extras")
        t.event("fail", "Falta algo.")
        t.say("Aviso")
    out = buffer.getvalue()
    assert "Ouigo" in out and "Aviso" in out and "Falta algo." in out


def test_guides_define_known_steps():
    for guide in checkout.GUIDES.values():
        assert guide.final in guide.steps
        assert set(guide.stages.values()) <= set(guide.steps)


def test_stage_of_paths():
    ouigo = checkout.Ouigo.stage(checkout.Ouigo.__new__(checkout.Ouigo), "/es/booking/options/out")
    assert ouigo == "extras"
    iryo = checkout.Iryo.__new__(checkout.Iryo)
    assert iryo.stage("/booking/seats") == "asiento"
    assert iryo.stage("/booking/travels") == "tren"
