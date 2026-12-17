import json
import threading
from datetime import date

import pytest
from typer.testing import CliRunner

from trenes import cli, planner, prices, store
from trenes.errors import UsageError
from trenes.models import SearchResult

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
    monkeypatch.setattr(planner.ouigo, "Browser", Nothing)
    monkeypatch.setattr(planner.renfe, "search", lambda client, a, b, day, adults, window: answer("renfe", day, a))
    monkeypatch.setattr(planner.ouigo, "search", lambda browser, a, b, day, back, cards: [answer("ouigo", day, a)])
    monkeypatch.setattr("trenes.schedule.today", lambda: date(2027, 1, 20))
    return calls, special


def ask(*options):
    return run.invoke(cli.app, ["precios", "Madrid", "Barcelona", "--mes", "2027-02", *options])


def data(*options):
    return json.loads(ask(*options, "--json").stdout)


def flat(result):
    return " ".join(result.output.split())


def test_month_asks_only_renfe_once_for_each_day(web):
    calls, special = web
    special["renfe", 9] = 2130
    result = ask()
    assert result.exit_code == 0
    assert len(calls) == 28 and {c[0] for c in calls} == {"renfe"}
    assert "Más barato: mar 9 feb, 21,30 €." in flat(result)
    assert "Sin consultar: ouigo, iryo." in flat(result)


def test_each_reason_without_price_is_different(web):
    _, special = web
    special.update({("renfe", 1): "ok", ("renfe", 2): "no_trains", ("renfe", 3): "upstream_unavailable"})
    result = ask()
    text = flat(result)
    assert all(word in text for word in ("sin plazas", "sin trenes", "fallo"))
    assert "renfe: ha fallado mié 3 feb." in text
    rows = data()["out"]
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
    a, b = cli.route("Madrid", "Barcelona")
    planner.search([planner.Request(a, b, date(2027, 2, d), None, prices.Window(), prices.Window(), [None])
                    for d in (5, 6)], ["ouigo"])
    assert len(calls) == 2


def test_exit_code_when_every_search_fails(web):
    _, special = web
    special.update({("renfe", d): "upstream_unavailable" for d in range(1, 29)})
    assert ask().exit_code == 5


def test_round_trip_shows_both_directions(web):
    calls, _ = web
    found = data("--ida-y-vuelta")
    assert len(found["out"]) == len(found["back"]) == 28
    assert len(calls) == 56 and len({c[1] for c in calls}) == 2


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


def test_wrong_options_do_not_search(web):
    calls, _ = web
    for options in (["--franja", "x"], ["--operadores", "iryo"]):
        assert isinstance(ask(*options).exception, UsageError)
    assert not calls


def test_month_does_not_save_history_or_plans(web):
    ask()
    assert sorted(p.name for p in store.home().iterdir()) == ["cache"]


def test_grid_fits_in_80_columns(web, monkeypatch):
    monkeypatch.setattr(cli.out, "_width", 80)
    result = ask("--adultos", "3", "--descuento", "familia-general")
    lines = result.output.splitlines()
    assert max(map(len, lines)) <= 80
    assert any(line.split() == ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"] for line in lines)
    assert sum(line.count("€") for line in lines if line.count("≈") == 7) == 28
