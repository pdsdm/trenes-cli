import threading
from datetime import date

import pytest

from trenes import history, planner, store, tui
from trenes.errors import UsageError
from trenes.schedule import Rule
from trenes.stations import resolve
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
