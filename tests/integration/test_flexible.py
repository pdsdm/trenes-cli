import copy
import json
import random
from datetime import date, timedelta

import pytest

from trenes.core.errors import UsageError
from trenes.core.models import SearchResult
from trenes.monitoring import notifications
from trenes.planning import flexible, planner
from trenes.storage import store

from .helpers import call

PRICES = {"out": {"2027-02-05": 1900, "2027-02-12": 2400, "2027-02-19": 3500, "2027-02-26": 2200},
          "back": {"2027-02-07": 2900, "2027-02-14": 1900, "2027-02-21": 2500, "2027-02-28": 3200, "2027-02-15": 100}}
ACCEPT = ("--viaje", "2", "--vuelta", "2027-02-15", "--aplicar")


@pytest.fixture
def prices(monkeypatch, train):
    state = {"table": copy.deepcopy(PRICES), "other": 9000, "asked": [], "failed": set()}

    def fake(requests, operators, progress=None, fresh=True, stats=None, live=False):
        def result(operator, way, day):
            state["asked"].append((operator, way, day.isoformat()))
            if day.isoformat() in state["failed"]:
                return SearchResult(operator, day, "blocked", message="refused")
            cents = state["table"][way].get(day.isoformat(), state["other"])
            return SearchResult(operator, day, "ok", [train(operator, day, "18:00", "21:00", cents)])
        found = []
        for r in requests:
            way = "back" if r.origin.code == "BARCE" else "out"
            found.append({"out": [result(o, way, r.day) for o in operators],
                          "back": [result(o, "back", r.back) for o in operators] if r.back else []})
        return found

    monkeypatch.setattr(planner, "search", fake)
    monkeypatch.setattr("trenes.core.schedule.today", lambda: date(2027, 1, 20))
    return state


def find(*args):
    return call("encontrar", "Madrid", "Barcelona", "--ida", "viernes", "--vuelta", "domingo", "--mes", "2027-02",
                "--nombre", "feb", *(() if "--operadores" in args else ("--operadores", "renfe")), *args)


def total():
    return sum(planner.total(t) for t in store.load_plan("feb")["trips"])


def test_the_example_of_the_plan(prices):
    text = " ".join(find("--flexible", "1", "--presupuesto", "250").output.split())
    assert "Viaje 2: ahorra 18,00 €. Volver el lun 15 feb en lugar del dom 14 feb" in text
    assert "trenes cambios feb --viaje 2 --vuelta 2027-02-15 --aplicar" in text
    assert "Cabe en 250,00 €. Quedan 63,00 €." in text
    assert total() == 20500
    before = store.load_plan("feb")
    assert "lun 15 feb" in call("cambios", "feb", "--viaje", "2").output
    assert store.load_plan("feb") == before
    call("cambios", "feb", *ACCEPT)
    after = store.load_plan("feb")
    assert total() == 18700 and after["trips"][1]["back"] == "2027-02-15"
    assert [t for t in after["trips"] if t["n"] != 2] == [t for t in before["trips"] if t["n"] != 2]
    assert "No hay cambios" in call("cambios", "feb").output


def test_new_dates_use_the_operators_of_the_plan(prices):
    find("--operadores", "renfe,ouigo,iryo")
    assert {operator for operator, *_ in prices["asked"]} == {"renfe", "ouigo", "iryo"}
    prices["asked"].clear()
    call("cambios", "feb")
    assert {o for o, way, day in prices["asked"] if day == "2027-02-15"} == {"renfe", "ouigo", "iryo"}


def test_only_renfe_and_each_day_once(prices):
    find()
    assert {operator for operator, *_ in prices["asked"]} == {"renfe"}
    assert len(prices["asked"]) == len(set(prices["asked"])) == 24
    assert ("renfe", "back", "2027-03-01") in prices["asked"]


def test_zero_margin_keeps_the_dates(prices):
    data = json.loads(find("--flexible", "0", "--json").output)
    assert len(prices["asked"]) == 8
    assert all(not t["options"] for t in data["trips"]) and data["combination"]["saving_cents"] == 0


def test_combination_is_applied_only_on_request(prices):
    prices["table"]["out"]["2027-02-18"] = 500
    data = json.loads(find("--json").output)
    assert data["combination"]["saving_cents"] == 4800 and data["combination"]["total_cents"] == 15700
    assert total() == 20500
    result = json.loads(call("cambios", "feb", "--aplicar", "--json").output)
    assert result["applied"] and total() == 15700


def test_small_saving_does_not_move_a_date(prices):
    prices["table"]["back"]["2027-02-15"] = 1800
    text = " ".join(find().output.split())
    assert "No hay cambios" in text and "hasta 1,00 € en el viaje 2" in text
    assert "-1,00" in call("cambios", "feb", "--viaje", "2").output


@pytest.mark.parametrize("state", planner.LOCKED)
def test_bought_leg_does_not_move(prices, state):
    find()
    doc = store.load_plan("feb")
    trip = doc["trips"][1]
    out, back = (dict(trip["bookings"][0], trains={d: trip["bookings"][0]["trains"][d]}, total_cents=PRICES[d][trip[d]])
                 for d in ("out", "back"))
    out["state"] = state
    trip["bookings"] = [out, back]
    planner.save(doc)
    call("cambios", "feb", *ACCEPT)
    trip = store.load_plan("feb")["trips"][1]
    assert trip["bookings"][0] == out and (trip["out"], trip["back"]) == ("2027-02-12", "2027-02-15")
    with pytest.raises(UsageError, match="No hay otra opción"):
        call("cambios", "feb", "--viaje", "2", "--ida", "2027-02-11", "--aplicar")


def test_bought_and_skipped_trips_have_no_options(prices):
    find()
    doc = store.load_plan("feb")
    doc["trips"][0]["bookings"][0]["state"] = "paid"
    doc["trips"][1]["skip"] = True
    planner.save(doc)
    data = json.loads(call("cambios", "feb", "--json").output)
    assert [(t["n"], bool(t["options"])) for t in data["trips"]] == [(1, False), (3, True), (4, True)]
    with pytest.raises(UsageError, match="saltado"):
        call("cambios", "feb", "--viaje", "2")


def test_failed_days_are_shown(prices):
    prices["failed"] = {"2027-02-15"}
    output = find().output
    assert "Sin respuesta: vuelta lun 15 feb (renfe: refused)" in output and "No hay cambios" in output


def test_trip_without_trains_gets_another_date(prices):
    prices["table"]["back"]["2027-02-14"] = 20000
    text = " ".join(find("--max", "50").output.split())
    assert "Viaje 2: hay trenes por 25,00 €" in text
    call("cambios", "feb", *ACCEPT)
    assert planner.is_complete(store.load_plan("feb")["trips"][1])


def test_limits_apply_to_new_dates(prices):
    data = json.loads(find("--llega-antes", "20:00", "--json").output)
    assert all(not t["options"] for t in data["trips"])


def test_budget_that_does_not_fit(prices):
    result = find("--presupuesto", "100")
    assert "No cabe en 100,00" in result.output
    before = store.load_plan("feb")
    with pytest.raises(UsageError, match="no cabe en el presupuesto"):
        call("cambios", "feb", "--presupuesto", "100", "--aplicar")
    assert store.load_plan("feb") == before


@pytest.mark.parametrize("args", [("--vuelta", "2027-02-15"), ("--viaje", "2", "--ida", "2027-02-11"),
                                  ("--viaje", "2", "--presupuesto", "9"), ("--operadores", "ouigo")])
def test_wrong_options_are_refused(prices, args):
    find()
    with pytest.raises(UsageError):
        call("cambios", "feb", *args)


def test_days_do_not_overlap_and_nobody_travels_in_the_past(prices, monkeypatch):
    rng = random.Random(3)
    for number in range(40):
        prices["table"] = {way: {(date(2027, 2, 1) + timedelta(days=n)).isoformat(): rng.randrange(1000, 9000, 100)
                                 for n in range(-4, 40)} for way in ("out", "back")}
        first = date(2027, 2, 1)
        days = []
        while len(days) < 5:
            last = first + timedelta(days=rng.randint(0, 2))
            days.append((first, last))
            first = last + timedelta(days=rng.randint(1, 3))
        monkeypatch.setattr("trenes.core.schedule.today", lambda: date(2027, 2, 1))
        from trenes.core.schedule import Rule
        from trenes.core.stations import resolve
        plan = planner.new_plan("x", resolve("Madrid"), resolve("Barcelona"), Rule.parse("lun"), Rule.parse("lun"),
                                days, [], [None], None, "best", ["renfe"])
        planner.refresh(plan, plan["trips"])
        explored, _ = flexible.explore(plan, 2, ["renfe"])
        spent = sum(planner.total(t) or 0 for t in plan["trips"])
        for budget in (None, spent * 3 // 4):
            best = flexible.combine(plan, explored, budget)
            after = copy.deepcopy(plan)
            flexible.apply(after, best.options)
            assert sum(planner.total(t) or 0 for t in after["trips"]) == best.total_cents
            spans = [(t["out"], t["back"]) for t in after["trips"]]
            assert all(a[1] < b[0] for a, b in zip(spans, spans[1:]))
            assert spans[0][0] >= "2027-02-01"
        for item in explored:
            others = [(t["out"], t["back"]) for t in plan["trips"] if t is not item.trip]
            for option in item.options:
                assert option.days[0] <= option.days[1]
                assert not any(option.days[0] <= b and a <= option.days[1] for a, b in others)


def test_suggested_commands_repeat_the_options_that_are_not_saved(prices):
    prices["table"]["out"]["2027-02-05"] = 9000
    find()
    prices["table"]["out"]["2027-02-03"] = 100
    text = " ".join(call("cambios", "feb", "--flexible", "2").output.split())
    line = "trenes cambios feb --viaje 1 --ida 2027-02-03 --flexible 2 --aplicar"
    assert line in text and "trenes cambios feb --flexible 2 --aplicar" in text
    assert "--vuelta FECHA --flexible 2 --aplicar" in " ".join(
        call("cambios", "feb", "--viaje", "1", "--flexible", "2").output.split())
    assert call(*line.split()[1:]).exit_code == 0
    assert store.load_plan("feb")["trips"][0]["out"] == "2027-02-03"


def test_suggested_commands_repeat_the_operators_that_are_not_saved(prices):
    call("plan", "Madrid", "Barcelona", "--ida", "viernes", "--vuelta", "domingo", "--mes", "2027-02", "--nombre", "feb")
    text = " ".join(call("cambios", "feb", "--operadores", "renfe,ouigo").output.split())
    assert "--vuelta 2027-02-15 --operadores renfe,ouigo --aplicar" in text
    assert "--operadores" not in call("cambios", "feb").output


@pytest.fixture
def watched(prices, monkeypatch):
    sent = []
    monkeypatch.setattr(notifications, "notify", lambda *text: sent.append(text) or True)
    prices["table"]["back"]["2027-02-15"] = 9000
    find()

    def check(*args):
        sent.clear()
        result = call("vigilar", "feb", "--una-vez", *args)
        return " ".join(result.output.replace("\xa0", " ").split()), len(sent)
    return check


def test_vigilar_alerts_once_for_cheaper_dates(prices, watched):
    assert watched("--flexible", "1")[1] == 0
    plan = store.load_plan("feb")["trips"]
    prices["table"]["back"]["2027-02-15"] = 100
    text, count = watched()
    assert count == 1 and "Viaje 2 (vie 12 feb): otras fechas ahorran 18,00 €." in text
    assert "Volver el lun 15 feb" in text and "Revisa con `trenes cambios feb --viaje 2`" in text
    assert [t["back"] for t in store.load_plan("feb")["trips"]] == [t["back"] for t in plan]
    assert watched()[1] == 0
    prices["failed"].add("2027-02-15")
    assert watched()[1] == 0
    prices["failed"].clear()
    assert watched()[1] == 0
    prices["table"]["back"]["2027-02-15"] = 50
    assert watched()[1] == 1
    prices["table"]["back"]["2027-02-15"] = 9000
    assert watched()[1] == 0
    prices["table"]["back"]["2027-02-15"] = 100
    assert watched()[1] == 1
    watched("--flexible", "0")
    assert "watch" not in store.load_plan("feb")


def test_vigilar_dates_respect_the_saving_and_failed_searches(prices, watched):
    prices["table"]["back"]["2027-02-15"] = 100
    assert watched("--flexible", "1", "--ahorro", "19")[1] == 0
    prices["failed"].add("2027-02-14")
    assert watched("--ahorro", "0")[1] == 0
    prices["failed"].clear()
    assert watched("--ahorro", "18")[1] == 1


def test_vigilar_without_flexible_asks_only_the_plan_dates(prices, watched):
    prices["asked"].clear()
    watched()
    assert "2027-02-15" not in {day for *_, day in prices["asked"]}
