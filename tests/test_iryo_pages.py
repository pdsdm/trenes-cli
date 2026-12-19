import webbrowser
from pathlib import Path

import pytest
from typer.testing import CliRunner

from trenes import cli, planner, store
from trenes.cli import common
from trenes.cli import iryo as iryo_cli

PAGE = (Path(__file__).parent / "fixtures" / "iryo.txt").read_text(encoding="utf-8")


def page(day, back=False):
    text = PAGE.replace("05 feb", f"{day:02} feb").replace("05 Febrero", f"{day:02} Febrero")
    if back:
        text = text.replace("Madrid-Atocha", "@").replace("Barcelona-Sants", "Madrid-Atocha").replace("@", "Barcelona-Sants")
    return text


@pytest.fixture
def copies(market, monkeypatch):
    state = {"answers": [], "opened": []}
    monkeypatch.setattr(common, "need_terminal", lambda command: None)
    monkeypatch.setattr(iryo_cli, "clipboard", lambda: "")
    monkeypatch.setattr(iryo_cli, "iryo_answer", lambda seen: (state["answers"].pop(0), ""))
    monkeypatch.setattr(webbrowser, "open", lambda url: state["opened"].append(url) or True)
    call("plan", "Madrid", "Barcelona", "--ida", "viernes@cualquiera", "--vuelta", "domingo@cualquiera",
         "--mes", "2027-02", "--nombre", "feb")
    return state


def call(*args, **kw):
    return CliRunner().invoke(cli.app, list(args), catch_exceptions=False, **kw)


def status():
    return [t["checks"][d]["iryo"]["status"] for t in store.load_plan("feb")["trips"] for d in ("out", "back")]


def test_all_pages_open_first_and_any_order_works(copies):
    days = [(5, False), (7, True), (12, False), (14, True), (19, False), (21, True), (26, False), (28, True)]
    copies["answers"] = [page(*d) for d in reversed(days)]
    text = call("iryo", "feb").output
    assert len(copies["opened"]) == 8 and status() == ["ok"] * 8
    assert "Viaje 4, vuelta dom 28 feb: 15 trenes" in text
    for trip in store.load_plan("feb")["trips"]:
        for d in planner.directions(trip):
            assert {t["departure"][:10] for t in trip["trains"][d] if t["operator"] == "iryo"} == {trip[d]}


def test_wrong_and_repeated_pages_are_not_saved(copies):
    copies["answers"] = [page(5), page(5), page(6), page(7), "hola", page(7, True), "t"]
    text = " ".join(call("iryo", "feb").output.split())
    assert status() == ["ok", "ok"] + ["not_checked"] * 6
    assert "Ya he leído esa página" in text and "No veo trenes" in text
    assert text.count("no es de ninguna búsqueda pendiente") == 2


def test_groups_open_one_after_the_other(copies):
    copies["answers"] = [page(7, True), page(5), "t"]
    text = call("iryo", "feb", "--a-la-vez", "2").output
    assert len(copies["opened"]) == 4 and "(3-4 de 8)" in text


def test_one_page_explains_the_exact_problem(copies):
    copies["answers"] = [page(6), "s", "t"]
    assert "Has copiado el 6 feb" in call("iryo", "feb", "--viaje", "1", "--a-la-vez", "1").output
