import copy

import pytest

from trenes.core import extras
from trenes.core.errors import UsageError
from trenes.core.models import Fare, SearchResult, Train
from trenes.core.stations import resolve
from trenes.operators import iryo, ouigo, renfe
from trenes.storage import cache


@pytest.fixture
def ouigo_train(fixture):
    return ouigo.parse(fixture("ouigo_extras"), "outbound")[0]


@pytest.fixture
def renfe_train(fixture):
    fares = [Fare(b["product_family_id"], round(b["price"] * 100), b["product_family_id"], renfe.offers(b, 1))
             for b in fixture("renfe_extras")]
    return Train("renfe", "1", "AVE", "2027-02-09T06:16:00+01:00", "2027-02-09T09:30:00+01:00", "A", "B", fares=fares)


def best(train, text, adults):
    q = extras.quotes(train, extras.parse(text), adults)[0]
    return q.fare.family, q.total_cents, q.missing


def test_parse():
    assert extras.parse("Asiento, equipaje:2,XL") == {"asiento": 1, "maleta": 2, "asiento-xl": 1}
    assert extras.parse("") == extras.parse("nada") == extras.parse(None) == {}
    for wrong in ("piscina", "maleta:0", "maleta:x", "cambios:2"):
        with pytest.raises(UsageError):
            extras.parse(wrong)


@pytest.mark.parametrize("text, family, cents", [
    ("", "OUIGO_ESSENTIAL", 5800),
    ("asiento", "OUIGO_ESSENTIAL", 6600),
    ("asiento,asiento-xl", "OUIGO_ESSENTIAL", 7000),
    ("maleta", "OUIGO_ESSENTIAL", 6400),
    ("asiento,maleta:2,ouifun", "OUIGO_PLUS", 7400),
    ("asiento,cambios,reembolso,maleta:2", "OUIGO_FULL", 9200),
    ("cambios,reembolso", "OUIGO_ESSENTIAL", 8200),
])
def test_ouigo_chooses_the_cheapest_way_for_two(ouigo_train, text, family, cents):
    assert best(ouigo_train, text, 2) == (family, cents, ())


def test_ouigo_luggage_limit_and_missing_extra(ouigo_train):
    assert best(ouigo_train, "maleta:4", 2) == ("OUIGO_ESSENTIAL", 8200, ())
    assert best(ouigo_train, "maleta:5", 2)[2] == ("maleta",)
    assert best(ouigo_train, "bici", 2)[2] == ("bici",)


def test_upgrade_is_shown_only_when_it_is_worth_it(ouigo_train):
    wants = {"asiento": 1, "maleta": 2}
    (better,) = extras.upgrades(extras.quotes(ouigo_train, wants, 2), wants, 2)
    assert better.quote.fare.family == "OUIGO_FULL"
    assert better.loose_cents > better.more_cents == 1800
    dear = copy.deepcopy(ouigo_train)
    dear.fares = [f for f in dear.fares if f.family == "OUIGO_ESSENTIAL"]
    assert extras.upgrades(extras.quotes(dear, wants, 2), wants, 2) == []


def test_a_small_step_shows_what_the_cheap_fare_does_not_sell(renfe_train):
    step = extras.upgrades(extras.quotes(renfe_train, {}, 1), {}, 1)[0]
    assert (step.quote.fare.family, step.more_cents, step.unsold) == ("SC_F_ELIGE", 441, ("cambios",))


@pytest.mark.parametrize("text, family, cents", [
    ("", "SC_F_BASICO", 4407), ("maleta", "SC_F_BASICO", 4407), ("bici,silencio", "SC_F_BASICO", 4407),
    ("cambios", "SC_F_ELIGE", 4848), ("cambios,reembolso,asiento", "SC_F_ELIGE", 6348),
    ("asiento-xl", "SC_F_ECONFORT", 7036), ("comida", "SC_F_PREMIUM", 8936),
    ("asiento-xl,asiento,reembolso,mascota", "SC_F_PREMIUM", 8936),
])
def test_renfe_fares(renfe_train, text, family, cents):
    assert best(renfe_train, text, 1) == (family, cents, ())


def test_renfe_extra_must_cover_every_leg():
    def item(name, kind, price, leg):
        return {"name": name, "product_type": kind, "leg_ids": [leg], "passenger_fares": [{"price": price}]}

    bundle = {"product_family_id": "SC_F_BASICO", "items": [
        item("Selección de Asiento - x", "SF", 2.5, "a"), item("Selección de Asiento - x", "SF", 2.5, "b"),
        item("Mascota - x", "MD", 10, "a"), item("Box Frío - x", "FB", 15.35, "a"), item("Box Dulce - x", "FB", 11, "b")]}
    found = {o.covers: o.cents for o in renfe.offers(bundle, 2)}
    assert found == {("maleta",): 0, ("asiento",): 500, ("comida",): 1100}


def test_avlo_sells_the_luggage():
    bundle = {"product_family_id": "X", "items": [
        {"name": "Equipaje Grande AVLO - x", "product_code": "SC_PR_ADD_EQUI_AVLO", "product_type": "LU", "leg_ids": ["a"],
         "passenger_fares": [{"price": 10.0}]}]}
    assert [(o.covers, o.cents) for o in renfe.offers(bundle, 1)] == [(("maleta",), 1000)]


def test_iryo_extras_are_approximate(fixture):
    train = iryo.parse(fixture("iryo"), resolve("Madrid"), resolve("Barcelona"))[0]
    q = extras.quotes(train, {"maleta": 1, "cambios": 1}, 1)[0]
    assert (q.fare.name, q.total_cents, q.approx) == ("Inicial Superior", 4710, True)
    assert extras.quotes(train, {"asiento-xl": 1}, 1)[0].fare.name == "Infinita"


def test_extras_are_not_saved(ouigo_train):
    saved = ouigo_train.to_dict()
    assert all(set(f) == {"name", "total_cents", "family"} for f in saved["fares"])
    assert not extras.known(Train.from_dict(saved))
    assert extras.quotes(Train.from_dict(saved), {"asiento": 1}, 1)[0].missing == ("asiento",)


def test_a_fresh_search_keeps_the_extras(ouigo_train):
    session = cache.Session()
    for _ in range(2):
        result = session.get(["ouigo", "x"], lambda: [SearchResult("ouigo", ouigo_train.leaves.date(), "ok", [ouigo_train])])[0]
        assert extras.known(result.trains[0])
        result.trains[0].fares.clear()
