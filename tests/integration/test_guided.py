import pytest

from trenes import checkout
from trenes.storage import store

from .helpers import call, flat, make_plan, trip


@pytest.fixture
def guided(opened, monkeypatch):
    seen = {"opened": opened, "urls": [], "orders": [], "closed": 0}

    def run(self):
        seen["orders"].append(self.order)
        return True

    monkeypatch.setattr(checkout.Window, "open", lambda self, url: seen["urls"].append(url))
    real = checkout.Window.close
    monkeypatch.setattr(checkout.Window, "close", lambda self: (seen.update(closed=seen["closed"] + 1), real(self))[0])
    monkeypatch.setattr(checkout.Ouigo, "run", run)
    call("personas", "añadir", "ana", "--nombre", "Ana", "--apellidos", "Dos", "--descuento", "ninguno")
    make_plan("--operadores", "ouigo", "--para", "ana")
    return seen


def test_comprar_asks_for_the_contact_data_once_and_fills_the_shop(guided):
    result = call("comprar", "feb", "--viaje", "1", input="s\nana@example.com\n600000000\np\nABC\n")
    assert "Ouigo pide el email" in flat(result)
    (order,) = guided["orders"]
    assert order.travellers[0]["email"] == "ana@example.com" and order.total_cents == 9000
    assert order.times == ["19:00", "22:00", "19:00", "22:00"]
    assert (guided["opened"], guided["closed"]) == ([], 1)
    assert trip()["bookings"][0]["state"] == "paid" and store.people()["ana"]["phone"] == "+34600000000"
    assert "Ouigo pide" not in call("comprar", "feb", "--viaje", "2", input="s\nn\n").output


def test_without_contact_data_or_with_the_option_it_opens_the_link(guided):
    call("comprar", "feb", "--viaje", "1", input="s\n\n\nn\n")
    call("comprar", "feb", "--viaje", "2", "--solo-enlace", input="s\nn\n")
    assert len(guided["opened"]) == 2 and guided["urls"] == []


def test_chrome_failure_uses_the_link(opened):
    call("personas", "añadir", "ana", "--nombre", "Ana", "--apellidos", "Dos", "--descuento", "ninguno")
    call("personas", "completar", "ana", "--email", "ana@example.com", "--telefono", "600000000")
    make_plan("--operadores", "ouigo", "--para", "ana")
    result = call("comprar", "feb", "--viaje", "1", input="s\nn\n")
    assert "Chrome no ha arrancado" in flat(result) and len(opened) == 1
