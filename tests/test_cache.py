import json
import os
import stat
import threading
import time
import webbrowser
from datetime import date, datetime, timedelta, timezone

import pytest
from typer.testing import CliRunner

from trenes import cache, cli, copies, history, planner, quota, store, watch
from trenes.cli import common
from trenes.cli import iryo as iryo_cli
from trenes.models import SearchResult
from trenes.schedule import Window
from trenes.stations import resolve

MADRID, BARCELONA = resolve("Madrid"), resolve("Barcelona")
DAY, BACK = date(2027, 2, 5), date(2027, 2, 7)


class Nothing:
    def __enter__(self):
        return self

    def __exit__(self, *error):
        pass

    def close(self):
        pass


class Web:
    def __init__(self, train):
        self.calls, self.price, self.status, self.clock = [], 5000, "ok", datetime(2027, 1, 20, 9, tzinfo=timezone.utc)
        self.train = train

    def answer(self, operator, day):
        if self.status not in cache.KEPT:
            return SearchResult(operator, day, self.status, message="refused")
        trains = [self.train(operator, day, "18:00", "21:00", self.price),
                  self.train(operator, day, "20:00", "23:00", self.price, available=False)]
        for item in trains:
            item.fetched_at = self.clock.isoformat(timespec="seconds")
        return SearchResult(operator, day, "ok", trains)

    def renfe(self, client, origin, destination, day, adults, window):
        self.calls.append("renfe")
        return self.answer("renfe", day)

    def iryo(self, browser, origin, destination, day, adults):
        self.calls.append("iryo")
        return self.answer("iryo", day)

    def ouigo(self, browser, origin, destination, day, back, cards):
        self.calls.append("ouigo")
        return [self.answer("ouigo", d) for d in (day, back) if d]


@pytest.fixture
def web(monkeypatch, train):
    fake = Web(train)
    monkeypatch.setattr(planner.renfe, "Client", Nothing)
    monkeypatch.setattr(planner.ouigo, "Client", Nothing)
    monkeypatch.setattr(planner.iryo, "browser", Nothing)
    monkeypatch.setattr(planner.renfe, "search", fake.renfe)
    monkeypatch.setattr(planner.ouigo, "search", fake.ouigo)
    monkeypatch.setattr(planner.iryo, "search", fake.iryo)
    monkeypatch.setattr(cache, "now", lambda: fake.clock)
    monkeypatch.setattr("trenes.schedule.today", lambda: date(2027, 1, 20))
    return fake


def ask(fresh=False, operators=("renfe", "ouigo"), stats=None, **changes):
    values = {"origin": MADRID, "destination": BARCELONA, "day": DAY, "back": None, "out_window": Window(),
              "back_window": Window(), "cards": [None], **changes}
    return planner.search([planner.Request(**values)], list(operators), fresh=fresh, stats=stats)[0]


def call(*args):
    return CliRunner().invoke(cli.app, list(args), catch_exceptions=False)


def test_same_search_uses_the_copy_until_it_expires(web):
    first = ask()
    web.clock += timedelta(minutes=14, seconds=59)
    web.price = 9000
    second = ask()
    assert len(web.calls) == 2 and all(r.cached for r in second["out"])
    assert [r.trains for r in first["out"]] == [r.trains for r in second["out"]]
    assert [t.available for t in second["out"][0].trains] == [True, False]
    web.clock += timedelta(seconds=1)
    third = ask()
    assert len(web.calls) == 4 and not any(r.cached for r in third["out"])
    assert third["out"][0].trains[0].cheapest.total_cents == 9000


def test_fresh_search_asks_and_renews_the_copy(web):
    ask()
    web.price = 4000
    assert not ask(fresh=True)["out"][0].cached
    assert len(web.calls) == 4
    assert ask()["out"][0].trains[0].cheapest.total_cents == 4000 and len(web.calls) == 4


@pytest.mark.parametrize("changes", [
    {"origin": BARCELONA, "destination": MADRID}, {"day": DAY + timedelta(days=1)}, {"cards": [None, None]}])
def test_different_searches_do_not_share_a_copy(web, changes):
    ask()
    ask(**changes)
    assert len(web.calls) == 4


def test_only_ouigo_depends_on_the_return_and_the_discount(web):
    ask()
    full = ask(cards=["familia-especial"])
    assert web.calls.count("renfe") == 1 and web.calls.count("ouigo") == 2
    assert full["out"][0].trains[0].cheapest.total_cents == 2500
    assert ask()["out"][0].trains[0].cheapest.total_cents == 5000
    ask(back=BACK)
    assert web.calls.count("renfe") == 2 and web.calls.count("ouigo") == 3


def test_windows_are_respected(web):
    late = Window.parse("19:00-23:00")
    ask()
    assert [len(r.trains) for r in ask(out_window=late)["out"]] == [2, 1]
    assert web.calls.count("renfe") == 2 and web.calls.count("ouigo") == 1


def test_failed_search_is_not_kept(web):
    web.status = "blocked"
    assert ask()["out"][0].status == "blocked"
    web.status = "ok"
    result = ask()["out"][0]
    assert result.status == "ok" and not result.cached and len(web.calls) == 4


def test_departed_trains_are_not_shown(web):
    web.clock = datetime(2027, 2, 5, 16, 55, tzinfo=timezone.utc)
    ask()
    web.clock += timedelta(minutes=10)
    result = ask(operators=["renfe"])["out"][0]
    assert result.cached and [f"{t.leaves:%H:%M}" for t in result.trains] == ["20:00"]


@pytest.mark.parametrize("text", ["", "{", "[]", "{}", '{"fetched_at": "x"}', '{"fetched_at": 1, "results": []}'])
def test_damaged_copy_is_ignored(web, text):
    ask()
    for path in cache.folder().iterdir():
        path.write_text(text)
    assert ask()["out"][0].status == "ok" and len(web.calls) == 4


def test_copy_from_the_future_is_ignored(web):
    ask()
    web.clock -= timedelta(hours=1)
    ask()
    assert len(web.calls) == 4


def test_search_works_when_the_copy_cannot_be_saved(web, home):
    (home / "cache").write_text("not a folder")
    assert ask()["out"][0].status == "ok"


def test_copies_are_private_and_old_ones_are_removed(web):
    ask(cards=["estudiante"])
    paths = list(cache.folder().iterdir())
    assert len(paths) == 2 and all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in paths)
    for path in paths:
        os.utime(path, (time.time() - 1000,) * 2)
    ask(fresh=True, operators=["renfe"], day=BACK)
    assert not set(paths) & set(cache.folder().iterdir())


def test_equal_requests_at_the_same_time_ask_once():
    calls, stats = [], cache.Stats()
    session = cache.Session(stats=stats)

    def slow():
        calls.append(1)
        time.sleep(0.05)
        return [SearchResult("renfe", DAY, "blocked")]
    threads = [threading.Thread(target=session.get, args=(["x"], slow)) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(calls) == 1 and (stats.queries, stats.copies) == (1, 3)
    assert 0.04 < stats.waited < 0.5


def test_search_command_shows_the_time_and_the_copy(web):
    args = ("buscar", "Madrid", "Barcelona", "-d", "2027-02-05", "--operadores", "renfe,ouigo")
    first = " ".join(call(*args).output.split())
    assert "Precios consultados: renfe 10:00, ouigo 10:00." in first and "Son precios guardados" not in first
    web.clock += timedelta(minutes=5)
    again = call(*args, "--directo", "--tiempos").output
    assert "renfe 10:00" in again and "Son precios guardados" in again
    assert "Consultas: 0. Copias usadas: 2." in again and len(web.calls) == 2
    data = json.loads(call(*args, "--json").stdout)
    assert data["out"][0]["cached"] and data["out"][0]["fetched_at"] == "2027-01-20T09:00:00+00:00"
    assert "renfe 10:05" in call(*args, "--actualizar").output and len(web.calls) == 4


def test_plan_uses_copies_and_the_rest_asks_again(web, monkeypatch):
    monkeypatch.setattr(common, "need_terminal", lambda command: None)
    monkeypatch.setattr(webbrowser, "open", lambda url: True)
    monkeypatch.setattr(watch, "notify", lambda *text: True)
    make = ("plan", "Madrid", "Barcelona", "--ida", "vie", "--desde", "2027-02-05", "--hasta", "2027-02-05",
            "--operadores", "renfe,ouigo")
    call(*make, "--nombre", "a")
    web.clock += timedelta(minutes=5)
    call(*make, "--nombre", "b")
    assert len(web.calls) == 2
    key = store.load_plan("b")["trips"][0]["bookings"][0]["trains"]["out"]
    assert len(history.series(key, 1, [None])) == 1
    for count, args in ((4, ("actualizar", "b")), (6, ("vigilar", "b", "--una-vez")),
                        (7, ("comprar", "b", "--viaje", "1", "--si", "--sin-esperar"))):
        web.clock += timedelta(minutes=1)
        call(*args)
        assert len(web.calls) == count


def month(fresh=False, **options):
    requests = [planner.Request(MADRID, BARCELONA, date(2027, 2, d), None, Window(), Window(), [None])
                for d in range(1, 29)]
    return [r["out"][0] for r in planner.search(requests, ["iryo"], fresh=fresh, **options)]


@pytest.mark.parametrize("fresh, total", [(False, 28), (True, 36)])
def test_iryo_month_continues_where_it_stopped(web, fresh, total):
    for done, calls in ((12, 12), (24, 24), (28, total)):
        assert [r.status for r in month(fresh)].count("ok") == done
        assert len(web.calls) == calls
        if calls != 28:
            month(fresh)
            assert len(web.calls) == calls
        web.clock += quota.PERIOD


def test_iryo_prices_are_kept_twelve_hours(web):
    ask(operators=["iryo"])
    web.clock += timedelta(hours=11)
    assert ask(operators=["iryo"])["out"][0].cached and len(web.calls) == 1
    web.clock += timedelta(hours=1)
    ask(operators=["iryo"])
    assert len(web.calls) == 2


def test_iryo_refusal_stops_every_search_and_keeps_old_prices(web):
    ask(operators=["iryo"])
    web.status = "blocked"
    web.clock += timedelta(hours=1)
    result = ask(fresh=True, operators=["iryo"])["out"][0]
    assert result.status == "ok" and result.cached and result.message == "refused"
    month()
    assert len(web.calls) == 2


def test_purchase_check_ignores_the_limit_and_the_copies(web):
    copies.save(MADRID, BARCELONA, DAY, [web.train("iryo", DAY, "18:00", "21:00", 1000)])
    month()
    web.price = 9000
    request = planner.Request(MADRID, BARCELONA, DAY, None, Window(), Window(), [None])
    result = planner.search([request], ["iryo"], live=True)[0]["out"][0]
    assert result.trains[0].cheapest.total_cents == 9000


@pytest.fixture
def no_wait(web, monkeypatch):
    waits = []

    def wait(left):
        if quota.free_at():
            web.clock += quota.PERIOD
        waits.append(left)
        return True
    monkeypatch.setattr(iryo_cli, "wait_for_iryo", wait)
    return waits


def test_complete_month_fills_every_day(web, no_wait):
    result = call("precios", "Madrid", "Barcelona", "--mes", "2027-02", "--operadores", "renfe,iryo", "--completo", "--json")
    rows = json.loads(result.stdout)["out"]
    assert {r["operators"][2]["status"] for r in rows} == {"price"} and no_wait == [16, 4]
    assert web.calls.count("renfe") == web.calls.count("iryo") == 28


def test_complete_plan_and_refresh_fill_every_trip(web, no_wait):
    call("plan", "Madrid", "Barcelona", "--ida", "vie", "--vuelta", "dom", "--desde", "2027-02-01", "--hasta",
         "2027-03-31", "--nombre", "a", "--operadores", "renfe,iryo", "--completo")
    trips = store.load_plan("a")["trips"]
    assert len(trips) == 8 and not any(map(planner.needs_iryo, trips)) and web.calls.count("iryo") == 16
    web.clock += timedelta(hours=13)
    call("actualizar", "a", "--completo")
    assert not any(map(planner.needs_iryo, store.load_plan("a")["trips"])) and web.calls.count("iryo") == 32
    assert web.calls.count("renfe") == 32


def test_complete_stops_when_iryo_always_fails(web, no_wait):
    web.status = "upstream_unavailable"
    call("precios", "Madrid", "Barcelona", "--mes", "2027-02", "--operadores", "iryo", "--completo")
    assert len(no_wait) == 2
