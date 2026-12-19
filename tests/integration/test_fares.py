import pytest

from trenes.core.errors import UsageError
from trenes.core.models import Fare, Offer
from trenes.planning import planner
from trenes.storage import store

from .helpers import call, flat, make_plan, trip


@pytest.fixture
def with_extras(opened, monkeypatch):
    plain = planner.search

    def search(*args, **kwargs):
        found = plain(*args, **kwargs)
        for results in found:
            for direction in results:
                for train in (t for r in results[direction] for t in r.trains):
                    base = train.fares[0]
                    base.extras = [Offer("Asiento", ("asiento",), 400), Offer("Maleta", ("maleta",), 600, 2)]
                    train.fares.append(Fare("plus", base.total_cents + 800, "PLUS", [
                        Offer("Asiento", ("asiento",), 0), Offer("Maleta", ("maleta",), 0)]))
        return found

    monkeypatch.setattr(planner, "search", search)
    make_plan("--operadores", "ouigo")
    return opened


def test_enter_buys_the_cheapest_ticket(with_extras):
    result = call("comprar", "feb", "--viaje", "1", input="s\n\n\n\np\n\n")
    assert "asiento (4,00" in flat(result)
    assert "outboundProductFamilyId=BASIC" in with_extras[0]
    assert trip()["bookings"][0]["total_cents"] == 9000


def test_extras_change_the_fare_the_total_and_the_link(with_extras):
    result = call("comprar", "feb", "--viaje", "1", input="s\npiscina\nasiento, maleta\n\n\np\n\n")
    assert "No conozco el extra 'piscina'" in flat(result)
    assert with_extras[0].count("ProductFamilyId=PLUS") == 2
    booking = trip()["bookings"][0]
    assert (booking["total_cents"], booking["state"]) == (10600, "paid")
    assert booking["choice"]["out"]["fare"] == "plus"


def test_another_fare_can_be_chosen(with_extras):
    call("comprar", "feb", "--viaje", "1", "--extras", "asiento", input="s\n2\n9\n\np\n\n")
    assert "outboundProductFamilyId=PLUS" in with_extras[0] and "inboundProductFamilyId=BASIC" in with_extras[0]
    assert trip()["bookings"][0]["total_cents"] == 5800 + 4400


def test_options_work_without_questions(with_extras):
    result = call("comprar", "feb", "--viaje", "1", "--si", "--sin-esperar", "--extras", "asiento")
    assert "Añade: Asiento (4,00" in flat(result)
    assert trip()["bookings"][0]["total_cents"] == 9800


def test_missing_extra_stops_the_purchase(with_extras):
    with pytest.raises(UsageError, match="bicicleta"):
        call("comprar", "feb", "--viaje", "1", "--si", "--sin-esperar", "--extras", "bici")
    call("comprar", "feb", "--viaje", "1", "--extras", "bici", input="s\n\n\nn\n")
    assert with_extras == [] and trip()["bookings"][0]["state"] == "planned"


def test_fares_command_changes_nothing(with_extras):
    before = store.load_plan("feb")
    output = flat(call("tarifas", "feb", "--viaje", "1", "--extras", "asiento,maleta"))
    assert "plus" in output and "Lo más barato de cada operador" in output
    assert "Por 8,00" in flat(call("tarifas", "feb", "--viaje", "1"))
    assert store.load_plan("feb") == before and with_extras == []
