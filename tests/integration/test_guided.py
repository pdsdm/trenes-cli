import pytest

from trenes import checkout
from trenes.core.errors import UsageError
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
    monkeypatch.setattr(checkout.Guide, "run", run)
    call("personas", "añadir", "ana", "--nombre", "Ana", "--apellidos", "Dos", "--descuento", "ninguno")
    make_plan("--operadores", "ouigo", "--para", "ana")
    return seen


def test_comprar_asks_for_the_contact_data_once_and_fills_the_shop(guided):
    result = call("comprar", "feb", "--viaje", "1", input="s\nana@example.com\n600000000\np\nABC\n")
    assert "Ouigo pide el email" in flat(result) and "acepto por ti las condiciones de Ouigo" in flat(result)
    (order,) = guided["orders"]
    assert order.travellers[0]["email"] == "ana@example.com" and order.total_cents == 9000
    assert order.times == ["19:00", "22:00", "19:00", "22:00"]
    assert (guided["opened"], guided["closed"]) == ([], 1)
    assert trip()["bookings"][0]["state"] == "paid" and store.people()["ana"]["phone"] == "+34600000000"
    assert "Ouigo pide" not in call("comprar", "feb", "--viaje", "2", input="s\nn\n").output


def test_ouigo_asks_for_the_family_data(guided):
    call("personas", "añadir", "ana", "--nombre", "Ana", "--apellidos", "Dos", "--descuento", "familia-general")
    make_plan("--operadores", "ouigo", "--para", "ana", "--reemplazar")
    result = call("comprar", "feb", "--viaje", "1",
                  input="s\ndni\n00000000T\nMadrid\nFN-1\nana@example.com\n600000000\nn\n")
    assert "Ouigo pide el documento y los datos de familia numerosa de Ana" in flat(result)
    (order,) = guided["orders"]
    assert order.cards and order.travellers[0]["card_number"] == "FN-1" and order.travellers[0]["phone"]


def test_without_contact_data_or_with_the_option_it_opens_the_link(guided):
    call("comprar", "feb", "--viaje", "1", input="s\n\n\nn\n")
    result = call("comprar", "feb", "--viaje", "2", "--solo-enlace", input="s\nn\n")
    assert "condiciones de Ouigo" not in flat(result)
    assert len(guided["opened"]) == 2 and guided["urls"] == []


def test_chrome_failure_uses_the_link(opened):
    call("personas", "añadir", "ana", "--nombre", "Ana", "--apellidos", "Dos", "--descuento", "ninguno")
    call("personas", "completar", "ana", "--email", "ana@example.com", "--telefono", "600000000")
    make_plan("--operadores", "ouigo", "--para", "ana")
    result = call("comprar", "feb", "--viaje", "1", input="s\nn\n")
    assert "Chrome no ha arrancado" in flat(result) and len(opened) == 1


def renfe_plan(*args):
    call("plan", "Madrid", "Barcelona", "--ida", "vie", "--mes", "febrero", "--nombre", "feb", "--operadores", "renfe",
         "--para", "ana", "--reemplazar", *args)


def test_renfe_is_guided_for_one_adult_one_way(guided):
    renfe_plan()
    result = call("comprar", "feb", "--viaje", "1", input="s\nana@example.com\n600000000\ndni\n00000000T\nn\n")
    assert "Renfe pide el email, el teléfono y el documento" in flat(result)
    assert "acepto por ti las condiciones de Renfe" in flat(result)
    (order,) = guided["orders"]
    leg = order.legs["out"]
    assert (leg.leaves, leg.arrives, order.total_cents) == ("18:00", "21:00", 6000) and guided["opened"] == []


def test_renfe_is_guided_with_a_family_discount(guided):
    call("personas", "añadir", "ana", "--nombre", "Ana", "--apellidos", "Dos", "--descuento", "familia-general")
    renfe_plan()
    call("comprar", "feb", "--viaje", "1",
         input="s\nana@example.com\n600000000\n1/3/1990\ndni\n00000000T\nMadrid\nFN-1\nn\n")
    (order,) = guided["orders"]
    assert order.travellers[0]["card_number"] == "FN-1"
    assert order.card == "familia-general" and guided["opened"] == []


def test_renfe_is_guided_for_a_round_trip(guided):
    renfe_plan("--vuelta", "dom")
    call("comprar", "feb", "--viaje", "1", input="s\nana@example.com\n600000000\ndni\n00000000T\nn\n")
    (order,) = guided["orders"]
    assert list(order.legs) == ["out", "back"] and guided["opened"] == []


def test_unknown_seat_is_rejected(guided):
    with pytest.raises(UsageError, match="ventana o pasillo"):
        call("comprar", "feb", "--asiento", "techo")


def iryo_plan(market):
    market["iryo"] = True
    call("plan", "Madrid", "Barcelona", "--ida", "vie", "--mes", "febrero", "--nombre", "feb", "--operadores", "iryo",
         "--para", "ana", "--reemplazar")


def test_iryo_is_guided_in_its_own_chrome_profile(guided, market, monkeypatch):
    profiles = []
    real = checkout.Window.__init__
    monkeypatch.setattr(checkout.Window, "__init__",
                        lambda self, headless=False, profile="chrome": (profiles.append(profile),
                                                                       real(self, headless, profile))[1])
    iryo_plan(market)
    result = call("comprar", "feb", "--viaje", "1", input="s\nana@example.com\n600000000\ndni\n00000000T\nn\n")
    assert "Iryo pide el email, el teléfono y el documento" in flat(result)
    assert "acepto por ti las condiciones de Iryo" in flat(result)
    (order,) = guided["orders"]
    assert order.legs["out"].service and profiles == ["iryo-chrome"] and guided["opened"] == []


def test_iryo_round_trip_is_one_guided_purchase(guided, market):
    market["iryo"] = True
    call("plan", "Madrid", "Barcelona", "--ida", "vie", "--vuelta", "dom", "--mes", "febrero", "--nombre", "feb",
         "--operadores", "iryo", "--para", "ana", "--reemplazar")
    call("comprar", "feb", "--viaje", "1", input="s\nana@example.com\n600000000\ndni\n00000000T\nn\n")
    (booking,) = trip()["bookings"]
    (order,) = guided["orders"]
    assert list(booking["trains"]) == ["out", "back"] and list(order.legs) == ["out", "back"]
    assert guided["urls"][0].count("%22direction%22") == 2 and guided["opened"] == []


def test_iryo_is_guided_with_saved_children_and_babies(guided, market):
    call("personas", "añadir", "nina", "--nombre", "Lucía", "--apellidos", "Dos", "--nacimiento", "02/04/2018", "--descuento", "ninguno")
    call("personas", "añadir", "beb", "--nombre", "Mateo", "--apellidos", "Dos", "--nacimiento", "10/08/2025", "--descuento", "ninguno")
    market["iryo"] = True
    call("plan", "Madrid", "Barcelona", "--ida", "vie", "--mes", "febrero", "--nombre", "feb", "--operadores", "iryo",
         "--para", "ana,nina,beb", "--reemplazar")
    call("comprar", "feb", "--viaje", "1", input="s\nana@example.com\n600000000\ndni\n00000000T\nn\n")
    (order,) = guided["orders"]
    assert [(k["name"], k["group"], k["birth"]) for k in order.kids] == [
        ("Lucía", "child", "02/04/2018"), ("Mateo", "baby", "10/08/2025")]
    url = guided["urls"][0]
    assert "%22type%22:%22CH%22" in url and "%22type%22:%22IN%22" in url and guided["opened"] == []


def test_iryo_children_without_saved_data_open_the_link_with_the_children(guided, market):
    market["iryo"] = True
    call("plan", "Madrid", "Barcelona", "--ida", "vie", "--mes", "febrero", "--nombre", "feb", "--operadores", "iryo",
         "--adultos", "1", "--ninos", "1", "--reemplazar")
    call("comprar", "feb", "--viaje", "1", input="s\nn\n")
    assert guided["orders"] == [] and len(guided["opened"]) == 1 and "%22type%22:%22CH%22" in guided["opened"][0]


def test_iryo_with_a_family_discount_is_guided(guided, market):
    call("personas", "añadir", "ana", "--nombre", "Ana", "--apellidos", "Dos", "--descuento", "familia-general")
    iryo_plan(market)
    result = call("comprar", "feb", "--viaje", "1",
                  input="s\nMadrid\n12345678\nana@example.com\n600000000\ndni\n00000000T\nn\n")
    assert "Iryo pide los datos de familia numerosa de Ana" in flat(result)
    (order,) = guided["orders"]
    assert order.discounts == ["familia-general"] and order.travellers[0]["card_number"] == "12345678"
    assert "discountCards%22:%5B%7B%22code%22:%22FAM%22" in guided["urls"][0] and guided["opened"] == []


def test_iryo_with_two_kinds_of_family_discount_opens_the_link(guided, market):
    call("personas", "añadir", "ana", "--nombre", "Ana", "--apellidos", "Dos", "--descuento", "familia-general")
    call("personas", "añadir", "luis", "--nombre", "Luis", "--apellidos", "Tres", "--descuento", "familia-especial")
    market["iryo"] = True
    call("plan", "Madrid", "Barcelona", "--ida", "vie", "--mes", "febrero", "--nombre", "feb", "--operadores", "iryo",
         "--para", "ana,luis", "--reemplazar")
    call("comprar", "feb", "--viaje", "1", input="s\nn\n")
    assert guided["orders"] == [] and len(guided["opened"]) == 1


def test_ouigo_is_guided_for_two_travellers(guided):
    call("personas", "añadir", "luis", "--nombre", "Luis", "--apellidos", "Tres", "--descuento", "ninguno")
    make_plan("--operadores", "ouigo", "--para", "ana,luis", "--reemplazar")
    call("comprar", "feb", "--viaje", "1", input="s\nana@example.com\n600000000\nn\n")
    (order,) = guided["orders"]
    assert [p["name"] for p in order.travellers] == ["Ana", "Luis"] and guided["opened"] == []


def test_renfe_is_guided_for_two_travellers(guided):
    call("personas", "añadir", "luis", "--nombre", "Luis", "--apellidos", "Tres", "--descuento", "ninguno")
    renfe_plan("--para", "ana,luis")
    result = call("comprar", "feb", "--viaje", "1",
                  input="s\ndni\n00000000T\nana@example.com\n600000000\ndni\n00000001R\nn\n")
    assert "Renfe pide el documento de Luis" in flat(result)
    (order,) = guided["orders"]
    assert [p["name"] for p in order.travellers] == ["Ana", "Luis"] and order.discounts == [None, None]


def test_renfe_asks_for_the_discount_data_of_the_second_traveller(guided):
    call("personas", "añadir", "luis", "--nombre", "Luis", "--apellidos", "Tres", "--descuento", "familia-general")
    renfe_plan("--para", "ana,luis")
    result = call("comprar", "feb", "--viaje", "1",
                  input="s\n1/3/1990\nMadrid\nFN-9\ndni\n00000000T\nana@example.com\n600000000\ndni\n00000001R\nn\n")
    assert "Renfe pide los datos del descuento de Luis" in flat(result)
    (order,) = guided["orders"]
    assert order.discounts == [None, "familia-general"] and order.travellers[1]["card_number"] == "FN-9"


def test_comprar_walks_every_trip_and_waits_after_each(guided):
    call("personas", "completar", "ana", "--email", "ana@example.com", "--telefono", "600000000")
    count = len(store.load_plan("feb")["trips"])
    assert count >= 3
    result = call("comprar", "feb", input="s\ns\np\nABC\nd\np\n\n")
    states = [t["bookings"][0]["state"] for t in store.load_plan("feb")["trips"]]
    assert states == ["planned", "paid", "unknown", "paid"]
    assert len(guided["orders"]) == 4 and "Viaje 1: 1 de 4" in flat(result) and "Viaje saltado" in flat(result)
    assert guided["closed"] == 4
    again = call("comprar", "feb", input="s\nn\n")
    assert "Comprueba antes estos viajes: 3" in flat(again)
