import json
from datetime import date, datetime, timedelta, timezone

import pytest

from trenes.cli import common
from trenes.core.errors import UsageError
from trenes.core.models import Fare
from trenes.planning import advice
from trenes.storage import history, store

from .helpers import call

SEEN = datetime(2027, 1, 20, 9, 0, tzinfo=timezone.utc)
FRIDAY = date(2027, 2, 5)


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr("trenes.core.schedule.today", lambda: date(2027, 1, 20))


@pytest.fixture
def plan(train):
    def make(trains, estimated=False, seen=SEEN, n=1):
        raw = []
        for day, hour, cents in trains:
            item = train("ouigo", day, hour, "23:30", cents)
            item.fetched_at, item.estimated = seen.isoformat(), estimated
            item.fares = [Fare("basic", cents, "BASIC")]
            raw.append(item.to_dict())
        booking = {"operator": "ouigo", "state": "planned", "total_cents": trains[0][2], "trains": {"out": raw[0]["key"]}}
        return {"version": 1, "name": "casa", "origin": "60000", "destination": "71801", "out": "vie", "back": None,
                "adults": 1, "cards": [None], "people": [], "max_price_cents": None, "prefer": "best", "operators": ["ouigo"],
                "trips": [{"n": n, "skip": False, "out": FRIDAY.isoformat(), "back": None, "pins": {},
                           "checks": {"out": {}, "back": {}}, "trains": {"out": raw, "back": []}, "bookings": [booking]}]}
    return make


def many(cents, days=5, hours=("18:00", "19:00"), start=FRIDAY, step=1):
    return [(start + timedelta(days=n * step), hour, cents) for n in range(days) for hour in hours]


def one(doc):
    (item,) = advice.for_plan(doc)
    return item


@pytest.mark.parametrize("cents,verdict,percent", [(2900, "low", -34), (3960, "low", -10), (4000, "normal", -9),
                                                   (4800, "normal", 9), (4840, "high", 10)])
def test_verdict_against_the_median(plan, cents, verdict, percent):
    history.record_plan(plan(many(4400)))
    item = one(plan([(FRIDAY, "18:00", cents)]))
    assert (item.verdict, item.percent, item.reference.median_cents) == (verdict, percent, 4400)


@pytest.mark.parametrize("trains", [many(4400, 4, ("17:00", "18:00", "19:00")), many(4400, 9, ("18:00",))])
def test_few_trains_or_few_days_give_no_advice(plan, trains):
    history.record_plan(plan(trains))
    item = one(plan([(FRIDAY, "18:00", 100)]))
    assert (item.verdict, item.percent, item.reference) == ("insufficient", None, None)


def test_many_observations_of_one_train_are_not_enough(plan):
    for hour in range(30):
        history.record_plan(plan([(FRIDAY, "18:00", 4400)], seen=SEEN + timedelta(hours=hour)))
    assert one(plan([(FRIDAY, "18:00", 4400)])).verdict == "insufficient"


def test_the_closest_comparison_with_enough_data_wins(plan):
    history.record_plan(plan(many(9000, 10, ("08:00",))))
    history.record_plan(plan(many(4400)))
    item = one(plan([(FRIDAY, "18:00", 4400)]))
    assert item.reference.scope == ("lead", "part") and item.reference.median_cents == 4400
    old = datetime(2026, 12, 1, tzinfo=timezone.utc)
    history.record_plan(plan(many(3000, 5, step=7), seen=old))
    assert one(plan([(FRIDAY, "18:00", 4400)])).reference.scope == ("lead", "part")
    assert one(plan([(FRIDAY, "18:00", 4400)], seen=old)).reference.median_cents == 3000


def test_estimated_prices_are_compared_only_with_estimated_prices(plan):
    history.record_plan(plan(many(4400), estimated=True))
    assert one(plan([(FRIDAY, "18:00", 4400)])).verdict == "insufficient"
    assert one(plan([(FRIDAY, "18:00", 4400)], estimated=True)).verdict == "normal"


def test_paid_skipped_and_past_trains_have_no_advice(plan, monkeypatch):
    paid, skipped, past = (plan([(FRIDAY, "18:00", 4400)]) for _ in range(3))
    paid["trips"][0]["bookings"][0]["state"] = "paid"
    skipped["trips"][0]["skip"] = True
    assert advice.for_plan(paid) == advice.for_plan(skipped) == []
    monkeypatch.setattr("trenes.core.schedule.today", lambda: date(2027, 2, 6))
    assert advice.for_plan(past) == []


def test_command(plan, monkeypatch):
    monkeypatch.setattr(common.out, "_width", 80)
    history.record_plan(plan(many(4400)))
    store.save_plan(plan([(FRIDAY, "18:00", 2900)], n=2))
    table = call("aconsejar", "casa")
    assert table.exit_code == 0, table.output
    assert "Comprar · -34 %" in table.output and "No predice" in table.output
    assert max(map(len, table.output.splitlines())) <= 80
    detail = " ".join(call("aconsejar", "casa", "--viaje", "2").output.split())
    assert "Mediana 44,00 €" in detail and "34 % por debajo" in detail and "15-30 días de antelación" in detail
    data = json.loads(call("aconsejar", "casa", "--json").stdout)["advice"][0]
    assert (data["trip"], data["verdict"], data["percent"], data["current_cents"]) == (2, "low", -34, 2900)
    with pytest.raises(UsageError):
        call("aconsejar", "casa", "--viaje", "9")


def test_command_with_few_data(plan):
    store.save_plan(plan([(FRIDAY, "18:00", 2900)]))
    assert "Datos insuficientes" in call("aconsejar", "casa").output
    assert "Hay 0 trenes de 0 días" in " ".join(call("aconsejar", "casa", "--viaje", "1").output.split())
