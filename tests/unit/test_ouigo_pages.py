from datetime import date

from test_checkout_pages import ANA, PAGES, Dom, Pages, play, touched

from trenes.checkout import Leg, Order, Ouigo, travellers_problem
from trenes.core.stations import resolve
from trenes.operators import ouigo as ouigo_operator

REAL = "ouigo/real"
LUIS = {**ANA, "name": "Luis", "surname": "Prueba Dos", "phone": "+34600000002"}
OUT = Leg("06472", date(2027, 2, 9), "07:15", "09:16", "OUIGO Esencial")
BACK = Leg("06553", date(2027, 2, 11), "14:57", "16:53", "OUIGO Esencial")
ADVANCE = ("press(byId('e2e_contact-form_submit-button'))", "'CONFIRMAR'", "press(byId('e2e_validate-button'))",
           "book-now_button")
ROUND_TRIP = [("/es-ES/contacts", "contacts"), ("/es-ES/options/outbound", "options-outbound"),
              ("/es-ES/options/inbound", "options-inbound"), ("/es-ES/basket", "basket"), ("/es-ES/payment", "payment")]
TWO = [("/es-ES/contacts", "contacts-two-adults"), ("/es-ES/options/outbound", "options-outbound"),
       ("/es-ES/options/inbound", "options-inbound"), ("/es-ES/basket", "basket-two-adults"),
       ("/es-ES/payment", "payment")]
PACKAGE = [("/es-ES/journey-package/outbound", "package"), ("/es-ES/contacts", "contacts")]


class Tree(Dom):
    def __init__(self, html):
        self.stack = []
        super().__init__(html)

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        self.stack.append(self.items[-1])

    def handle_endtag(self, tag):
        if self.stack and self.stack[-1]["tag"] == tag:
            self.stack.pop()

    def handle_data(self, data):
        if data.strip():
            self.words.append(data.strip())
            for item in self.stack:
                item["text"] += data.strip()


class Real(Pages):
    def load(self):
        name = self.steps[self.index][1]
        return Tree((PAGES / self.folder / f"{name}.html").read_text())


def shop(steps, order):
    pages = Real(steps, REAL, ADVANCE)
    pages.order = order
    return pages


def test_round_trip_walks_to_the_payment_page():
    pages = shop(ROUND_TRIP, Order([ANA], 1800, ["07:15", "09:16", "14:57", "16:53"], legs={"out": OUT, "back": BACK}))
    done, said = play(Ouigo, pages)
    assert done and pages.path == "/es-ES/payment"
    assert "El carrito está bien: 18,00 €." in " ".join(said).replace("\xa0", " ")
    assert touched(pages) == []


def test_two_adults_fill_the_second_form_and_pass_the_cart():
    pages = shop(TWO, Order([ANA, LUIS], 3600, ["07:15", "16:53"], legs={"out": OUT, "back": BACK}))
    done, said = play(Ouigo, pages)
    values = next(s for s in pages.scripts if "const values" in s)
    assert done and '"passengers.adults.1.firstName": "Luis"' in values
    assert "El carrito está bien: 36,00 €." in " ".join(said).replace("\xa0", " ")


def test_the_cart_with_two_travellers_does_not_read_a_price_as_a_count():
    text = "2 viajeros 9€ Viajero nº1 Ana Prueba uno 9€ Billete Esencial 9€ Viajero nº2 Luis Prueba dos 9€"
    order = Order([ANA, LUIS], 3600, [])
    assert travellers_problem(text, order) is None
    assert "3 viajeros" in travellers_problem("3 viajeros", order)


def test_package_page_picks_the_fare_of_the_plan():
    pages = shop(PACKAGE, Order([ANA], 900, [], legs={"out": OUT}))
    done, said = play(Ouigo, pages)
    assert any("e2e_package-selection-OUIGO_ESSENTIAL-book-now_button" in s for s in pages.pressed)
    assert "He elegido la tarifa OUIGO Esencial." in said and pages.path == "/es-ES/contacts"


def test_package_page_with_an_unknown_fare_is_left_to_the_user():
    other = Leg("06472", date(2027, 2, 9), "07:15", "09:16", "Nueva")
    pages = shop(PACKAGE, Order([ANA], 900, [], legs={"out": other}))
    play(Ouigo, pages)
    assert pages.pressed == [] or all("book-now" not in s for s in pages.pressed)


def test_the_link_sends_the_card_number_of_each_discount():
    madrid, valencia = resolve("Madrid"), resolve("Valencia")
    people = [{"name": "Ana", "surname": "Prueba", "card": "familia-general", "card_number": "FN-1"},
              {"name": "Luis", "surname": "Prueba", "card": None, "card_number": "XX"}]
    url = ouigo_operator.link(madrid, valencia, date(2027, 2, 9), None, people)
    assert "passengers%5B0%5D%5Bserial_number%5D=FN-1" in url and "passengers%5B1%5D%5Bserial_number%5D" not in url


KIDS = [("/es-ES/contacts", "contacts-kids"), ("/es-ES/options/outbound", "options-outbound"),
        ("/es-ES/options/inbound", "options-inbound"), ("/es-ES/basket", "basket-kids"), ("/es-ES/payment", "payment")]
KID = {"name": "Lucia", "surname": "Prueba Cinco", "group": "child", "birth": "02/04/2018"}
BABY = {"name": "Mateo", "surname": "Prueba Seis", "group": "baby", "birth": "10/08/2025"}


def test_children_and_babies_are_filled_in_their_own_forms():
    order = Order([ANA], 3200, ["07:15", "16:53"], legs={"out": OUT, "back": BACK}, kids=[KID, BABY])
    pages = shop(KIDS, order)
    done, said = play(Ouigo, pages)
    values = next(s for s in pages.scripts if "const values" in s)
    assert done and '"passengers.children.0.firstName": "Lucia"' in values
    assert '"passengers.children.0.birthdate": "02/04/2018"' in values
    assert '"passengers.babies.0.birthdate": "10/08/2025"' in values
    assert "El carrito está bien: 32,00 €." in " ".join(said).replace("\xa0", " ")


def test_the_cart_must_show_the_children_too():
    order = Order([ANA], 3200, [], kids=[KID, BABY])
    assert travellers_problem("3 viajeros Ana Lucia Mateo", order) is None
    assert "faltan estos viajeros: Mateo" in travellers_problem("3 viajeros Ana Lucia", order)
    assert "tiene 1 viajeros" in travellers_problem("1 viajero Ana Lucia Mateo", order)
