import pytest

from trenes import checkout
from trenes.core.models import Offer
from trenes.planning import planner

from .helpers import call, flat, make_plan, trip


@pytest.fixture
def guided(opened, monkeypatch):
    seen = {"opened": opened, "orders": [], "urls": []}
    monkeypatch.setattr(checkout.Window, "open", lambda self, url: seen["urls"].append(url))
    monkeypatch.setattr(checkout.Window, "close", lambda self: None)
    monkeypatch.setattr(checkout.Guide, "run", lambda self: seen["orders"].append(self.order) or True)
    call("personas", "añadir", "ana", "--nombre", "Ana", "--apellidos", "Dos", "--nacimiento", "01/01/1985", "--descuento", "ninguno")
    call("personas", "completar", "ana", "--email", "ana@example.com", "--telefono", "600000000")
    return seen


def test_ouigo_is_guided_with_saved_children_and_babies(guided):
    call("personas", "añadir", "nina", "--nombre", "Lucía", "--apellidos", "Dos", "--nacimiento", "02/04/2018", "--descuento", "ninguno")
    call("personas", "añadir", "beb", "--nombre", "Mateo", "--apellidos", "Dos", "--nacimiento", "10/08/2025", "--descuento", "ninguno")
    make_plan("--operadores", "ouigo", "--para", "ana,nina,beb")
    call("comprar", "feb", "--viaje", "1", input="s\nn\n")
    (order,) = guided["orders"]
    assert [(k["name"], k["group"], k["birth"]) for k in order.kids] == [
        ("Lucía", "child", "02/04/2018"), ("Mateo", "baby", "10/08/2025")]
    assert guided["opened"] == [] and trip()["bookings"][0]["state"] != "planned"


def test_children_without_saved_data_open_the_normal_link(guided):
    call("plan", "Madrid", "Barcelona", "--ida", "vie", "--mes", "febrero", "--nombre", "feb", "--operadores", "ouigo",
         "--adultos", "1", "--ninos", "1")
    result = call("comprar", "feb", "--viaje", "1", input="s\nn\n")
    assert guided["orders"] == [] and len(guided["opened"]) == 1 and "Añade 1 niño" in flat(result)


@pytest.fixture
def seats(guided, monkeypatch):
    plain = planner.search

    def search(*args, **kwargs):
        found = plain(*args, **kwargs)
        for results in found:
            for direction in results:
                for train in (t for r in results[direction] for t in r.trains):
                    train.fares[0].extras = [Offer("Asiento", ("asiento",), 300)]
        return found

    monkeypatch.setattr(planner, "search", search)
    make_plan("--operadores", "ouigo", "--para", "ana")
    return guided


def test_ouigo_takes_the_seat_option(seats):
    call("comprar", "feb", "--viaje", "1", "--si", "--asiento", "ventana", input="\n\nn\n")
    (order,) = seats["orders"]
    assert order.seat == "ventana" and order.wants_seat("out")


def test_ouigo_asks_for_the_seat_when_the_extra_is_chosen(seats):
    call("comprar", "feb", "--viaje", "1", "--extras", "asiento", input="s\n\n\np\nn\n")
    (order,) = seats["orders"]
    assert order.seat == "pasillo"
