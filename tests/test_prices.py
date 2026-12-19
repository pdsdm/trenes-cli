import json
import threading
import webbrowser
from datetime import date, timedelta

import pytest
from test_iryo_pages import page
from typer.testing import CliRunner

from trenes import cli, history, planner, prices, store
from trenes import copies as copied
from trenes.cli import common
from trenes.cli import iryo as iryo_cli
from trenes.errors import UsageError
from trenes.models import SearchResult
from trenes.stations import resolve

run = CliRunner()


class Nothing:
    def __enter__(self):
        return self

    def __exit__(self, *error):
        pass

    def close(self):
        pass


@pytest.fixture
def web(monkeypatch, train):
    calls, special, lock = [], {}, threading.Lock()

    def answer(operator, day, origin):
        with lock:
            calls.append((operator, origin.code, day))
        found = special.get((operator, day.day), 5000 + day.day)
        if isinstance(found, str):
            trains = [train(operator, day, "18:00", "21:00", 5000, available=False)] if found == "ok" else []
            return SearchResult(operator, day, found, trains, "Rechazada." if found == "blocked" else None)
        return SearchResult(operator, day, "ok", [train(operator, day, "18:00", "21:00", found)])

    monkeypatch.setattr(planner.renfe, "Client", Nothing)
    monkeypatch.setattr(planner.ouigo, "Client", Nothing)
    monkeypatch.setattr(planner.iryo, "browser", Nothing)
    monkeypatch.setattr(planner.renfe, "search", lambda client, a, b, day, adults, window: answer("renfe", day, a))
    monkeypatch.setattr(planner.ouigo, "search", lambda browser, a, b, day, back, cards: [answer("ouigo", day, a)])
    monkeypatch.setattr(planner.iryo, "search", lambda browser, a, b, day, adults: answer("iryo", day, a))
    monkeypatch.setattr("trenes.schedule.today", lambda: date(2027, 1, 20))
    return calls, special


def ask(*options):
    return run.invoke(cli.app, ["precios", "Madrid", "Barcelona", "--mes", "2027-02", *options])


def data(*options):
    return json.loads(ask(*options, "--json").stdout)


def flat(result):
    return " ".join(result.output.split())


def test_month_asks_each_operator_once_for_each_day(web):
    calls, special = web
    special["ouigo", 9] = 2130
    result = ask()
    assert result.exit_code == 0
    assert sorted(c[0] for c in calls) == ["iryo"] * 12 + ["ouigo"] * 28 + ["renfe"] * 28
    assert "iryo: he parado. Quedan 16 días sin consultar. Iryo limita las consultas." in flat(result)


def test_month_can_ask_only_renfe(web):
    calls, special = web
    special["renfe", 9] = 2130
    result = ask("--operadores", "renfe")
    assert len(calls) == 28 and {c[0] for c in calls} == {"renfe"}
    assert "Más barato: mar 9 feb, 21,30 €." in flat(result)
    assert "Sin consultar: ouigo, iryo." in flat(result)


def test_each_reason_without_price_is_different(web):
    _, special = web
    special.update({("renfe", 1): "ok", ("renfe", 2): "no_trains", ("renfe", 3): "upstream_unavailable"})
    result = ask("--operadores", "renfe")
    text = flat(result)
    assert all(word in text for word in ("sin plazas", "sin trenes", "fallo"))
    assert "renfe: ha fallado mié 3 feb." in text
    rows = data("--operadores", "renfe")["out"]
    assert [r["status"] for r in rows[:4]] == ["sold_out", "no_trains", "failed", "price"]
    assert rows[0]["total_cents"] is None
    assert [q["status"] for q in rows[3]["operators"]] == ["price", "not_checked", "not_checked"]


def test_the_lowest_operator_wins_and_a_failure_does_not_hide_a_price(web):
    _, special = web
    special.update({("ouigo", 1): 1900, ("renfe", 2): "upstream_unavailable"})
    rows = data("--operadores", "renfe,ouigo")["out"]
    assert rows[0]["total_cents"] == 1900
    assert rows[1]["total_cents"] == 5002 and rows[1]["operators"][0]["status"] == "failed"
    detail = flat(ask("--operadores", "renfe,ouigo", "--detalle"))
    assert "lun 1 feb 50,01 € 18:00 19,00 € 18:00 sin consultar" in detail


def test_a_refusal_stops_the_other_searches(web):
    calls, special = web
    special["ouigo", 3] = "blocked"
    result = ask("--operadores", "renfe,ouigo")
    assert len([c for c in calls if c[0] == "ouigo"]) == 3
    assert len([c for c in calls if c[0] == "renfe"]) == 28
    assert "ouigo: he parado. Quedan 25 días sin consultar." in flat(result)


def test_other_searches_continue_after_a_refusal(web):
    calls, special = web
    special["ouigo", 5] = "blocked"
    a, b = common.route("Madrid", "Barcelona")
    planner.search([planner.Request(a, b, date(2027, 2, d), None, prices.Window(), prices.Window(), [None])
                    for d in (5, 6)], ["ouigo"])
    assert len(calls) == 2


def test_exit_code_when_every_search_fails(web):
    _, special = web
    special.update({("renfe", d): "upstream_unavailable" for d in range(1, 29)})
    assert ask("--operadores", "renfe").exit_code == 5


def test_round_trip_shows_both_directions(web):
    calls, _ = web
    found = data("--ida-y-vuelta")
    assert len(found["out"]) == len(found["back"]) == 28
    assert len(calls) == 124 and len({c[1] for c in calls}) == 2


def test_discount_is_estimated(web):
    result = ask("--descuento", "familia-general")
    assert "≈40,01 €" in flat(result) and "Precio calculado" in flat(result)
    assert data("--descuento", "familia-general")["out"][0]["estimated"] is True


def test_only_direct_trains(train):
    item = train("renfe", date(2027, 2, 1), "18:00", "21:00", 5000)
    item.changes = 1
    result = SearchResult("renfe", date(2027, 2, 1), "ok", [item])
    assert prices.quote(result).status == "price"
    assert prices.quote(result, direct=True).status == "no_trains"


def test_current_month_starts_today_and_past_months_are_refused(web):
    assert prices.days_of("2027-01")[0] == date(2027, 1, 20)
    with pytest.raises(UsageError):
        prices.days_of("2026-12")


def test_only_the_chosen_weekdays_are_searched(web):
    calls, _ = web
    found = data("--dias", "domingo, Viernes,vie")
    assert [r["date"][-2:] for r in found["out"]] == ["05", "07", "12", "14", "19", "21", "26", "28"]
    assert found["weekdays"] == [4, 6]
    assert len(calls) == 24
    assert "Más barato: vie 5 feb" in flat(ask("--dias", "viernes,domingo"))


def test_chosen_weekdays_that_are_all_past_are_refused(monkeypatch):
    monkeypatch.setattr("trenes.schedule.today", lambda: date(2027, 1, 30))
    with pytest.raises(UsageError):
        prices.days_of("2027-01", [4])


def test_wrong_options_do_not_search(web):
    calls, _ = web
    for options in (["--franja", "x"], ["--dias", "x"], ["--dias", ""], ["--dias", "viernes,"], ["--iryo", "--json"]):
        assert isinstance(ask(*options).exception, UsageError)
    assert not calls


def test_month_saves_history_but_no_plans(web):
    ask("--ida-y-vuelta", "--adultos", "2", "--operadores", "renfe,ouigo")
    a, b = resolve("Madrid").code, resolve("Barcelona").code
    for way in ((a, b), (b, a)):
        assert {o: s.trains for o, s in history.route_summary(*way, 2, None).items()} == {"renfe": 28, "ouigo": 28}
    assert not history.route_summary(a, b, 1, None)
    assert store.plan_names() == []


def test_a_month_gives_enough_data_for_advice(web):
    run.invoke(cli.app, ["plan", "Madrid", "Barcelona", "--ida", "viernes@tarde", "--mes", "2027-02", "--nombre", "feb"])
    before = run.invoke(cli.app, ["aconsejar", "feb"])
    assert "Datos insuficientes" in before.output and "--mes 2027-02" in flat(before)
    ask()
    items = json.loads(run.invoke(cli.app, ["aconsejar", "feb", "--json"]).stdout)["advice"]
    assert len(items) == 4 and all(i["verdict"] != "insufficient" for i in items)


def test_grid_fits_in_80_columns(web, monkeypatch):
    monkeypatch.setattr(common.out, "_width", 80)
    result = ask("--adultos", "3", "--descuento", "familia-general")
    lines = result.output.splitlines()
    assert max(map(len, lines)) <= 80
    assert any(line.split() == ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"] for line in lines)
    assert sum(line.count("€") for line in lines if line.count("≈") == 7) == 28


@pytest.fixture
def copies(web, monkeypatch):
    state = {"answers": [], "opened": []}
    web[1].update({("iryo", d): "upstream_unavailable" for d in range(1, 29)})
    monkeypatch.setattr(common, "need_terminal", lambda command: None)
    monkeypatch.setattr(iryo_cli, "clipboard", lambda: "")
    monkeypatch.setattr(iryo_cli, "iryo_answer", lambda seen: (state["answers"].pop(0), ""))
    monkeypatch.setattr(webbrowser, "open", lambda url: state["opened"].append(url) or True)
    return state


def iryo_quotes(*options):
    return {r["date"]: r["operators"][2] for r in data(*options)["out"]}


def test_iryo_copies_join_the_month_and_stay_for_later(copies):
    copies["answers"] = [page(7), page(5), "t"]
    text = flat(ask("--iryo"))
    assert len(copies["opened"]) == 8
    assert "Ida dom 7 feb: 15 trenes" in text and "iryo: ha fallado" in text
    quotes = iryo_quotes()
    assert [d for d, q in quotes.items() if q["status"] == "price"] == ["2027-02-05", "2027-02-07"]
    copies["answers"] = ["t"]
    copies["opened"].clear()
    ask("--iryo")
    assert len(copies["opened"]) == 8 and not any("2027-02-05" in url for url in copies["opened"])


def test_iryo_copies_use_the_travellers_and_the_time_window(copies):
    copies["answers"] = [page(5), "t"]
    ask("--iryo")
    one = iryo_quotes()["2027-02-05"]
    family = iryo_quotes("--adultos", "2", "--descuento", "familia-especial")["2027-02-05"]
    assert not one["estimated"] and family["estimated"]
    assert family["total_cents"] == pytest.approx(one["total_cents"], abs=1)
    assert iryo_quotes("--franja", "madrugada")["2027-02-05"]["status"] == "no_trains"


def test_old_iryo_copies_are_ignored(copies, monkeypatch):
    copies["answers"] = [page(5), "t"]
    ask("--iryo")
    monkeypatch.setattr(copied, "VALID_FOR", timedelta(0))
    assert iryo_quotes()["2027-02-05"]["status"] == "not_checked"


def test_a_copy_is_shared_with_the_other_commands(copies):
    copies["answers"] = [page(5), page(7, True)]
    text = flat(run.invoke(cli.app, ["buscar", "Madrid", "Barcelona", "-d", "2027-02-05", "-r", "2027-02-07", "--iryo"]))
    assert len(copies["opened"]) == 2 and "iryo: los precios" not in text
    assert iryo_quotes()["2027-02-05"]["status"] == "price"
    run.invoke(cli.app, ["plan", "Madrid", "Barcelona", "--ida", "viernes@cualquiera", "--vuelta", "domingo@cualquiera",
                         "--mes", "2027-02", "--nombre", "feb"])
    checks = [t["checks"][d]["iryo"]["status"] for t in store.load_plan("feb")["trips"] for d in ("out", "back")]
    assert checks == ["ok", "ok"] + ["not_checked"] * 6


def test_copies_of_a_plan_keep_the_price_of_one_person(copies):
    run.invoke(cli.app, ["plan", "Madrid", "Barcelona", "--ida", "viernes@cualquiera", "--mes", "2027-02", "--adultos", "2",
                         "--nombre", "feb"])
    copies["answers"] = [page(5), "t"]
    run.invoke(cli.app, ["iryo", "feb"], catch_exceptions=False)
    pair = min(t["fares"][0]["total_cents"] for t in store.load_plan("feb")["trips"][0]["trains"]["out"]
               if t["operator"] == "iryo")
    assert iryo_quotes()["2027-02-05"]["total_cents"] * 2 == pair
