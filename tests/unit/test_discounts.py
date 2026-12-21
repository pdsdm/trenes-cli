from datetime import date

import pytest

from trenes.core import discounts
from trenes.core.errors import UsageError
from trenes.core.stations import resolve

MADRID, BARCELONA = resolve("Madrid"), resolve("Barcelona")
DAY = date(2027, 2, 5)


@pytest.mark.parametrize("cards, kind, day, cents", [
    (["familia-general", None], "AVE", DAY, 9000), (["familia-especial"] * 2, "AVE", DAY, 5000),
    (["dorada", None], "AVLO", DAY, 10000), (["dorada", None], "AVANT", date(2027, 2, 6), 8000),
    (["estudiante", None], "AVE", DAY, 10000),
])
def test_discounts(train, cards, kind, day, cents):
    item = train("renfe", day, "10:00", "13:00", 10000)
    item.kind = kind
    discounts.estimate(item, cards)
    assert item.cheapest.total_cents == cents and item.estimated == (cents != 10000)


@pytest.mark.parametrize("kind, cents, expected", [
    ("INTERCITY", 500, 500), ("INTERCITY", 1000, 750), ("AVE", 500, 375),
])
def test_dorada_does_not_discount_the_flat_intercity_fare(train, kind, cents, expected):
    item = train("renfe", DAY, "10:00", "13:00", cents)
    item.kind = kind
    discounts.estimate(item, ["dorada"])
    assert item.cheapest.total_cents == expected and item.estimated == (expected != cents)


def test_renfe_intercity_answer_keeps_the_flat_fare(train, fixture):
    from trenes.operators import renfe
    route = next(iter(renfe.parse_fares(fixture("renfe_intercity")).values()))
    item = train("renfe", DAY, "11:45", "12:55", 500)
    item.kind, item.fares = route["kind"], route["fares"]
    discounts.estimate(item, ["dorada"])
    basic = next(f for f in item.fares if f.name == "Básico")
    assert route["kind"] == "INTERCITY" and basic.total_cents == 500


def test_family_card_is_not_valid_abroad(train):
    item = train("renfe", DAY, "10:00", "13:00", 10000)
    discounts.estimate(item, ["familia-general"], discounts.is_abroad(BARCELONA, resolve("Marseille")))
    assert item.cheapest.total_cents == 10000


def test_discount_list():
    from trenes.core.discounts import parse_list
    assert parse_list("especial", 2) == (2, ["familia-especial"] * 2)
    assert parse_list("general,ninguno", None) == (2, ["familia-general", None])
    with pytest.raises(UsageError, match="3 adultos y 2 descuentos"):
        parse_list("general,ninguno", 3)
