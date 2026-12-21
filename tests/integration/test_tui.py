import threading
from datetime import date

import pytest

from trenes import tui
from trenes.core.errors import UsageError
from trenes.core.schedule import Rule
from trenes.core.stations import resolve
from trenes.planning import planner
from trenes.storage import history, store
from trenes.tui import PlanApp, PlanScreen, PlansScreen, Table, TrainsScreen


@pytest.fixture
def plan(market):
    doc = planner.new_plan("feb", resolve("Madrid"), resolve("Barcelona"), Rule.parse("fri"), Rule.parse("sun"),
                           [(date(2027, 2, d), date(2027, 2, d + 2)) for d in (5, 12, 19)], [], [None], None, "price",
                           ["renfe", "ouigo", "iryo"])
    planner.refresh(doc, doc["trips"])
    planner.save(doc)
    return market


def trip(n=1):
    return planner.trip_number(store.load_plan("feb"), n)


def text(app, selector):
    return str(app.screen.query_one(selector).render())


async def settle(app, pilot):
    await app.workers.wait_for_complete()
    await pilot.pause()


@pytest.mark.asyncio
async def test_list_opens_a_plan(plan):
    app = PlanApp()
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, PlansScreen)
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, PlanScreen)
        assert "270,00" in text(app, "#totals") and "trenes comprar feb" in text(app, "#totals")
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(app.screen, PlansScreen)


@pytest.mark.asyncio
async def test_empty_list():
    app = PlanApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        assert "No hay planes" in text(app, "#empty")


@pytest.mark.asyncio
async def test_pin_and_auto(plan):
    app = PlanApp("feb")
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        await pilot.press("down", "enter")
        await pilot.pause()
        assert isinstance(app.screen, TrainsScreen)
        assert app.screen.query_one("#out", Table).cursor_row == 1
        await pilot.press("up", "enter")
        await pilot.pause()
        assert trip(2)["pins"] == {"out": "renfe:1800:2027-02-12T18:00"}
        assert planner.total(trip(2)) == 10000 and not trip(1)["pins"]
        await pilot.press("tab", "up", "enter")
        await pilot.pause()
        assert set(trip(2)["pins"]) == {"out", "back"}
        await pilot.press("a", "shift+tab", "a")
        await pilot.pause()
        assert not trip(2)["pins"] and planner.total(trip(2)) == 9000


@pytest.mark.asyncio
async def test_skip_and_restore(plan):
    app = PlanApp("feb")
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("s")
        assert trip()["skip"] and "180,00" in text(app, "#totals")
        await pilot.press("s")
        assert not trip()["skip"]


@pytest.mark.asyncio
async def test_locked_trip_does_not_change(plan):
    doc = store.load_plan("feb")
    doc["trips"][0]["bookings"][0]["state"] = "paid"
    planner.save(doc)
    app = PlanApp("feb")
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("s")
        assert "No se puede saltar" in app.status and app.failed
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("up", "enter")
        await pilot.pause()
        assert "No se puede cambiar" in app.status
        assert store.load_plan("feb") == doc


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["enter", "m"])
async def test_late_train_is_refused(plan, key):
    doc = store.load_plan("feb")
    doc["max_price_cents"], doc["arrive_by"] = 5500, "20:30"
    planner.save(doc)
    app = PlanApp("feb")
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("up", key)
        await pilot.pause()
        assert "el límite es 20:30" in app.status and app.failed
        assert store.load_plan("feb") == doc


@pytest.mark.asyncio
async def test_train_above_the_limit_needs_its_own_key(plan):
    doc = store.load_plan("feb")
    doc["max_price_cents"] = 5500
    planner.save(doc)
    app = PlanApp("feb")
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("up", "enter")
        await pilot.pause()
        assert "Pulsa m" in app.status and not trip()["pins"]
        await pilot.press("m")
        await pilot.pause()
        assert trip()["no_limit"] == ["out"] and planner.total(trip()) == 10000


@pytest.mark.asyncio
async def test_edit_keeps_changes_from_another_command(plan):
    app = PlanApp("feb")
    async with app.run_test() as pilot:
        await pilot.pause()
        doc = store.load_plan("feb")
        doc["trips"][2]["skip"] = True
        planner.save(doc)
        await pilot.press("s")
        assert trip(1)["skip"] and trip(3)["skip"]


@pytest.mark.asyncio
async def test_busy_lock_is_shown(plan):
    app = PlanApp("feb")
    async with app.run_test() as pilot:
        await pilot.pause()
        with store.lock():
            await pilot.press("s")
            await pilot.press("r")
            await settle(app, pilot)
        assert "Otro comando" in app.status and app.failed and not trip()["skip"]


@pytest.mark.asyncio
async def test_refresh_is_responsive_and_merges(plan, monkeypatch):
    started, release, search = threading.Event(), threading.Event(), planner.search

    def slow(*args):
        started.set()
        assert release.wait(10)
        return search(*args)

    monkeypatch.setattr(planner, "search", slow)
    plan["out"] = 3000
    app = PlanApp("feb")
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        await pilot.press("r")
        while not started.is_set():
            await pilot.pause(0.01)
        await pilot.press("s")
        assert trip(1)["skip"]
        doc = store.load_plan("feb")
        doc["trips"][1]["bookings"][0]["state"] = "paid"
        doc["trips"][2]["checks"]["out"]["iryo"] = {"status": "ok", "message": None}
        planner.save(doc)
        await pilot.press("q")
        assert app.is_running and "Pulsa q otra vez" in app.status
        release.set()
        await settle(app, pilot)
        assert "actualizados" in app.status and not app.failed
    assert trip(1)["skip"] and planner.total(trip(1)) == 7000
    assert history.path().exists()
    assert trip(2)["bookings"][0]["state"] == "paid" and planner.total(trip(2)) == 9000
    assert trip(3)["checks"]["out"]["iryo"]["status"] == "ok" and planner.total(trip(3)) == 7000


@pytest.mark.asyncio
async def test_refresh_errors_are_shown(plan, monkeypatch):
    app = PlanApp("feb")
    async with app.run_test() as pilot:
        await pilot.pause()
        plan["renfe"] = "blocked"
        await pilot.press("r")
        await settle(app, pilot)
        assert "consultas fallidas en 3 viajes" in app.status
        assert "renfe ida: consulta rechazada" in text(app, "#detail")

        def broken(*args):
            raise RuntimeError("sin red")

        monkeypatch.setattr(planner, "refresh", broken)
        await pilot.press("r")
        await settle(app, pilot)
        assert "sin red" in app.status and app.failed and app.refreshing is None


def test_prices_are_not_mixed_with_a_replaced_plan(plan):
    old = store.load_plan("feb")
    store.save_plan({**old, "created": "other"})
    with pytest.raises(tui.ReplacedError):
        tui.merge_prices(old, old["trips"])


def test_run_rejects_an_unknown_plan():
    with pytest.raises(UsageError, match="No hay ningún plan"):
        tui.run("nada")


async def press(app, pilot, *keys):
    await pilot.press(*keys)
    await pilot.pause()


@pytest.mark.asyncio
async def test_cheaper_trip_and_undo(plan):
    app = PlanApp("feb")
    async with app.run_test(size=(80, 24)) as pilot:
        await press(app, pilot, "c")
        assert "No hay otra opción" in app.status and not app.undoable
        await press(app, pilot, "enter", "up", "enter", "escape")
        assert planner.total(trip()) == 10000
        assert "ahorrar 10,00" in text(app, "#detail").replace("\xa0", " ")
        await press(app, pilot, "c")
        assert planner.total(trip()) == 9000 and set(trip()["pins"]) == {"out", "back"}
        await press(app, pilot, "u")
        assert planner.total(trip()) == 10000 and set(trip()["pins"]) == {"out"}
        await press(app, pilot, "u")
        assert planner.total(trip()) == 9000 and not trip()["pins"]
        await press(app, pilot, "s", "u")
        assert not trip()["skip"]
        await press(app, pilot, "u")
        assert "No hay cambios" in app.status


@pytest.mark.asyncio
async def test_undo_keeps_new_prices_and_other_trips(plan):
    app = PlanApp("feb")
    async with app.run_test() as pilot:
        await press(app, pilot, "enter", "up", "enter")
        doc = store.load_plan("feb")
        doc["trips"][1]["skip"] = True
        planner.save(doc)
        plan["out"] = 3000
        await pilot.press("r")
        await settle(app, pilot)
        await press(app, pilot, "u")
        assert planner.total(trip()) == 7000 and trip(2)["skip"]


@pytest.mark.asyncio
@pytest.mark.parametrize("edit, words", [
    (lambda t: t["bookings"][0].update(state="paid"), "compra abierta o pagada"),
    (lambda t: t["pins"].clear(), "otro comando lo ha cambiado"),
])
async def test_undo_is_refused_after_a_purchase_or_another_change(plan, edit, words):
    app = PlanApp("feb")
    async with app.run_test() as pilot:
        await press(app, pilot, "enter", "up", "enter")
        doc = store.load_plan("feb")
        edit(doc["trips"][0])
        planner.save(doc)
        await press(app, pilot, "u")
        assert words in app.status and app.failed and store.load_plan("feb") == doc
        await press(app, pilot, "u")
        assert "No hay cambios" in app.status


@pytest.mark.asyncio
async def test_undo_waits_for_another_command(plan):
    app = PlanApp("feb")
    async with app.run_test() as pilot:
        await press(app, pilot, "s")
        with store.lock():
            await press(app, pilot, "u")
        assert "Otro comando" in app.status and trip()["skip"]
        await press(app, pilot, "u")
        assert not trip()["skip"]


@pytest.mark.asyncio
async def test_budget(plan):
    app = PlanApp("feb")
    async with app.run_test(size=(80, 24)) as pilot:
        await press(app, pilot, "b", *"x", "enter")
        assert "por ejemplo 250" in text(app, "#question")
        await press(app, pilot, "backspace", *"300,50", "enter")
        assert store.load_plan("feb")["budget_cents"] == 30050
        assert "quedan 30,50" in text(app, "#totals")
        await press(app, pilot, "b", "escape")
        assert store.load_plan("feb")["budget_cents"] == 30050
        await press(app, pilot, "b", *["backspace"] * 6, *"200", "enter")
        assert "te pasas 70,00" in text(app, "#totals")
        await press(app, pilot, "b", *["backspace"] * 6, "enter")
        assert store.load_plan("feb")["budget_cents"] is None and "Presupuesto" not in text(app, "#totals")


@pytest.mark.asyncio
async def test_trips_that_need_attention(plan):
    doc = store.load_plan("feb")
    doc["trips"][1]["bookings"][0]["state"] = "opened"
    doc["trips"][2].update(trains={"out": [], "back": []}, bookings=[])
    planner.save(doc)
    app = PlanApp("feb")
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        assert "los viajes 2, 3" in text(app, "#totals")
        assert app.screen._compositor.render_strips()[-1].text.rstrip().endswith("q Salir")
        for row in (1, 2, 1):
            await press(app, pilot, "n")
            assert app.screen.query_one(Table).cursor_row == row
        assert "compra sin confirmar" in text(app, "#detail")


def test_attention_ignores_skipped_and_past_trips(plan, monkeypatch):
    doc = store.load_plan("feb")
    doc["trips"][0]["bookings"] = []
    assert tui.attention(doc, doc["trips"][0]) == ["falta un tren"] and not tui.attention(doc, doc["trips"][1])
    assert tui.attention(doc, {**doc["trips"][0], "skip": True}) == []
    monkeypatch.setattr(tui, "parse_day", lambda text: date(2027, 3, 1))
    assert tui.attention(doc, doc["trips"][0]) == []


@pytest.mark.asyncio
async def test_difference_with_the_chosen_train(plan):
    app = PlanApp("feb")
    async with app.run_test(size=(80, 24)) as pilot:
        await press(app, pilot, "enter")
        assert "que el elegido" not in text(app, "#detail")
        await press(app, pilot, "up")
        assert "10,00\xa0€ más que el elegido" in text(app, "#detail")


async def fill(app, pilot, **values):
    for key, value in values.items():
        app.screen.query_one(f"#in-{key}").value = value
    await pilot.pause()


@pytest.mark.asyncio
async def test_search_saves_a_plan(market):
    from trenes.tui_search import NameScreen, SearchScreen

    app = PlanApp()
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(app.screen, SearchScreen)
        await fill(app, pilot, origin="Madrid", destination="Barcelona", day="2027-02-05", adults="2")
        await pilot.press("ctrl+r")
        await settle(app, pilot)
        table = app.screen.query_one("#out", Table)
        assert table.row_count == 2 and not app.screen.query_one("#back", Table).display
        await pilot.press("g")
        await pilot.pause()
        assert isinstance(app.screen, NameScreen)
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, PlanScreen)
        saved = store.load_plan("MADRI-BARCE-2027-02-05")
        assert saved["adults"] == 2 and len(saved["trips"]) == 1 and saved["trips"][0]["back"] is None


@pytest.mark.asyncio
async def test_search_round_trip_and_errors(market):
    from trenes.tui_search import SearchScreen

    app = PlanApp()
    async with app.run_test(size=(100, 40)) as pilot:
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()
        await pilot.press("ctrl+r")
        await pilot.pause()
        assert "Escribe el origen" in app.status and app.failed
        await fill(app, pilot, origin="Madrid", destination="Barcelona", day="2027-02-05", back="2027-02-07")
        await pilot.press("ctrl+r")
        await settle(app, pilot)
        assert isinstance(app.screen, SearchScreen)
        assert app.screen.query_one("#back", Table).display and app.screen.query_one("#back", Table).row_count == 2
        await pilot.press("g")
        await pilot.press("enter")
        await pilot.pause()
        assert store.load_plan("MADRI-BARCE-2027-02-05")["trips"][0]["back"] == "2027-02-07"


@pytest.mark.asyncio
async def test_buy_key_exits_with_the_plan(plan):
    app = PlanApp("feb")
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        await pilot.press("p")
        await pilot.pause()
    assert app.return_value == "feb"


def test_no_arguments_opens_the_interface_in_a_terminal(monkeypatch):
    from trenes.cli import application
    opened, bought = [], []
    monkeypatch.setattr(tui, "run", lambda name=None: opened.append(name) or "feb")
    monkeypatch.setattr(application.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(application.sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(application, "app", lambda args, **kw: bought.append(args))
    application.start(type("Ctx", (), {"invoked_subcommand": None})())
    assert opened == [None] and bought == [["comprar", "feb"]]


def test_no_arguments_prints_help_without_a_terminal():
    from .helpers import call

    result = call()
    assert result.exit_code == 2 and "Commands:" in result.output
