import re
from datetime import date

import pytest

from trenes import checkout
from trenes.checkout import Leg, Order, Ouigo, Renfe, surnames, total_of

ANA = {"name": "Ana", "surname": "García", "email": "ana@example.com", "phone": "+34600000000"}
FLEX = {"name": "FLEX!", "covers": ["cambios"], "units": 1, "cents": 700, "code": "FLEX"}
BAG = {"name": "Maleta", "covers": ["maleta"], "units": 2, "cents": 1200, "code": "BAG"}
SEAT = {"name": "Asiento", "covers": ["asiento"], "units": 1, "cents": 400, "code": "SEAT"}


class Shop:
    def __init__(self, paths, text="06:40 Madrid 09:45 Barcelona Total 48€", user=(), broken=()):
        self.paths, self.text, self.user, self.broken = list(paths), text, set(user), broken
        self.scripts, self.bags, self.absent = [], 0, []

    def ask(self, script):
        if script == "return location.pathname;":
            path = self.paths[0]
            if any(word in path for word in self.user):
                self.paths.pop(0)
            return path
        self.scripts.append(script)
        if any(word in script for word in self.broken):
            return False
        if "Object.entries(values)" in script:
            return []
        if "communityCode" in script:
            return self.absent
        if "return text()" in script:
            return self.text
        if "increment" in script:
            self.bags += 1
        if "reduce(" in script and "press(" not in script:
            return self.bags
        if "press(byId('e2e_contact-form_submit-button'))" in script or "CONFIRMAR" in script or "skip-button'));" in script and "flexibility" not in script or \
                "press(byId('e2e_validate-button'))" in script:
            self.paths.pop(0)
        return True


ALL = ["/es-ES/contacts", "/es-ES/options/outbound", "/es-ES/seat-map/outbound/0", "/es-ES/basket", "/es-ES/payment"]


def run(shop, **order):
    said, clock = [], iter(range(10**6))
    data = {"travellers": [ANA], "total_cents": 4800, "times": ["06:40", "09:45"], **order}
    return Ouigo(shop, Order(**data), said.append, lambda seconds: None, lambda: next(clock)).run(), " ".join(said)


@pytest.mark.parametrize("text, cents", [("Total 29€", 2900), ("Total 5€ Total 1.029,5 €", 102950), ("29€", None),
                                         ("Total Precio total 36,12€ 36,12 €", 3612)])
def test_total(text, cents):
    assert total_of(text) == cents


def test_every_page_rejects_the_optional_cookies():
    assert "didomi-notice-disagree-button" in checkout.HELPERS and "onetrust-reject-all-handler" in checkout.HELPERS
    assert "agree-button" not in checkout.HELPERS.replace("disagree-button", "") and "accept" not in checkout.HELPERS


def test_the_cheapest_ticket_goes_to_the_payment_page():
    shop = Shop(ALL)
    done, said = run(shop)
    assert done and "He aceptado las condiciones de Ouigo" in said and "48,00" in said
    assert not any(re.search(r"cardNumber|cryptogram|submit-card", s) for s in shop.scripts)
    assert not any("e2e_options_FLEX" in s for s in shop.scripts)


def test_the_family_data_is_filled_and_the_rest_is_for_the_user():
    person = {**ANA, "document_type": "nie", "document": "X0000000T", "region": "Baleares", "card_number": "FN-1"}
    shop = Shop(ALL)
    done, said = run(shop, travellers=[person], cards=True)
    script = next(s for s in shop.scripts if "communityCode" in s)
    assert done and "Los datos del descuento ya están" in said
    assert all(f'"{text}"' in script for text in ("NIE", "X0000000T", "islas baleares", "FN-1"))
    shop = Shop(ALL, user=("contacts",))
    shop.absent = ["número del carné"]
    assert "Completa en Chrome los datos del descuento: número del carné." in run(shop, cards=True)[1]
    assert not any("acknowledged" in s for s in shop.scripts)


def test_rejected_data_is_left_to_the_user():
    shop = Shop(ALL, broken=("includes('/contacts')",))
    done, said = run(shop)
    assert done and "Ouigo no ha aceptado los datos" in said and "He aceptado" not in said


def test_extras_are_added_and_the_seat_is_for_the_user():
    shop = Shop(ALL, user=("seat-map",))
    done, said = run(shop, extras={"out": [FLEX, BAG, SEAT, {**BAG, "code": "FREE", "cents": 0}]})
    scripts = " ".join(shop.scripts)
    assert done and shop.bags == 2 and "Elige el asiento en Chrome" in said
    assert "e2e_options_FLEX_toggle" in scripts and "FREE" not in scripts and "SEAT" not in scripts


@pytest.mark.parametrize("text, reason", [("06:40 09:45 Total 60€", "esperaba 48,00"), ("07:40 10:45 Total 48€", "no coincide")])
def test_a_wrong_basket_is_not_confirmed(monkeypatch, text, reason):
    monkeypatch.setattr(checkout, "USER_SECONDS", 50)
    shop = Shop(ALL[3:], text)
    done, said = run(shop)
    assert not done and reason in said and not any("press(byId('e2e_validate-button'))" in s for s in shop.scripts)


def test_a_changed_page_is_left_to_the_user(monkeypatch):
    monkeypatch.setattr(checkout, "USER_SECONDS", 50)
    shop = Shop(ALL[1:], broken=("e2e_options_FLEX_toggle",))
    done, said = run(shop, extras={"out": [FLEX]})
    assert not done and "No encuentro el extra «FLEX!»" in said and "Sigue tú" in said
    assert shop.paths[0] == ALL[1]


RENFE = [f"/coext/search{p}" for p in ("", "/results/outbound", "/enhance-flexibility", "/customize-travel", "/review-and-pay")]
LEG = Leg("03063", date(2027, 2, 9), "06:27", "09:50", "Básico")
DNI = {**ANA, "surname": "García López", "document_type": "dni", "document": "00000000T"}
PLACE = {"name": "Selección de Asiento", "covers": ["asiento"], "units": 1, "cents": 500, "code": None}
PET = {"name": "Mascota", "covers": ["mascota"], "units": 1, "cents": 1000, "code": None}
NEXT = ("press(button(/^Buscar billetes/))", "press(pick('buttonSummaryId'))", "press(pick('continuar-button'))",
        "press(pick('continuar-payment'))")


class RenfeShop:
    def __init__(self, text="9 de febrero · 06:27 - 09:50 Total Precio total 31,12€ 31,12 €", user=()):
        self.paths, self.text, self.user, self.scripts = list(RENFE), text, user, []
        self.session = False

    def ask(self, script):
        script = script.removeprefix(checkout.DEEP)
        if script == "return location.pathname;":
            path = self.paths[0]
            if any(word in path for word in self.user):
                self.paths.pop(0)
            return path
        self.scripts.append(script)
        if "pick('Login')" in script:
            return not self.session
        if "words(document.body)" in script:
            return self.text
        if "const wrong" in script or "const kind =" in script:
            return []
        if "split('-')[1]" in script:
            return "003" if "carriageButton" in script else "0"
        if "isSelected" in script:
            return "seat-003-9A"
        if any(word in script for word in NEXT):
            self.paths.pop(0)
        return True


def renfe(shop, person=DNI, total=3112, extras=(), seat=None, card=None, group=None, discounts=()):
    said, clock = [], iter(range(10**6))
    order = Order(group or [person], total, [], {"out": list(extras)}, legs={"out": LEG}, seat=seat, card=card,
                  discounts=list(discounts))
    done = Renfe(shop, order, said.append, lambda seconds: None, lambda: next(clock)).run()
    return done, " ".join(said), "\n".join(shop.scripts)


def test_renfe_fills_the_data_and_stops_before_the_payment_button():
    done, said, scripts = renfe(RenfeShop())
    assert done and "están bien: 31,12" in said and "Pulsa «Pagar con Tarjeta» en Chrome" in said
    assert "|03063|" in scripts and "|2027-02-09T06:27|" in scripts and "00000000T" in scripts and "0021" in scripts
    assert "error-terms" in scripts and "press(pick('payment-continue-button'))" not in scripts
    assert not re.search(r"cardNumber|cvv|cvc", scripts, re.I)
    assert "seat-card-button" not in scripts


@pytest.mark.parametrize("person, total", [(ANA, 3112), (DNI, 3000)])
def test_renfe_never_accepts_with_missing_data_or_another_price(person, total):
    done, said, scripts = renfe(RenfeShop(), person=person, total=total)
    assert done and "acepta las condiciones y paga tú" in said
    assert "error-terms" not in scripts and "press(pick('payment-continue-button'))" not in scripts


def test_renfe_presses_the_buyer_button_and_not_its_box():
    _, _, scripts = renfe(RenfeShop())
    assert "e.tagName === 'BUTTON' && e.id === 'buyerId'" in scripts and "pick('buyerId')" not in scripts


def test_renfe_leaves_the_button_to_a_user_with_a_session():
    shop = RenfeShop()
    shop.session = True
    done, said, scripts = renfe(shop)
    assert done and "Elige cómo pagar" in said and "press(pick('payment-continue-button'))" not in scripts


def test_renfe_picks_the_seat_in_the_chosen_coach():
    done, said, scripts = renfe(RenfeShop(), total=3612, extras=[PLACE], seat="ventana")
    assert done and "asiento 9A del coche 3" in said and "esperaba 36,12" in said
    assert r"/^seat-003-\d+[AD]$/" in scripts


def test_renfe_leaves_other_extras_and_the_free_choice_to_the_user():
    done, said, scripts = renfe(RenfeShop(user=("customize",)), extras=[PLACE, PET])
    assert done and "Añade en Chrome: el asiento, Mascota" in said and "continuar-payment'))" not in scripts.replace("!!pick", "")


def test_renfe_fills_the_family_discount_and_waits_for_the_document():
    person = {**DNI, "region": "Comunidad Valenciana", "birth": "1990-03-01"}
    shop = RenfeShop(user=("/search",))
    shop.paths = [RENFE[0], RENFE[-1]]
    done, said, scripts = renfe(shop, person, total=3150, card="familia-especial")
    assert done and "Escribe en Chrome el número de familia numerosa" in said and "están bien: 31,12" in said
    assert "TD_FAM_NUM_ESP" in scripts and '"valencia"' in scripts and "01/03/1990" in scripts
    assert "press(button(/^Buscar billetes/))" not in scripts and "'documentNumber'" not in scripts


def test_renfe_saves_the_family_number_and_searches():
    person = {**DNI, "region": "Cataluña", "birth": "1990-03-01", "card_number": "FN-1"}
    done, said, scripts = renfe(RenfeShop(), person, card="familia-general")
    assert done and "He añadido el descuento" in said
    assert "put('documentNumber', \"FN-1\")" in scripts and "press(button(/^Buscar billetes/))" in scripts


def test_renfe_tells_how_to_add_the_golden_card():
    shop = RenfeShop(user=("/search",))
    shop.paths = [RENFE[0], RENFE[-1]]
    done, said, scripts = renfe(shop, total=3500, card="dorada")
    assert done and "Añade la Tarjeta Dorada" in said and "esperaba 35,00" in said
    assert "familiaNumerosa" not in scripts


def test_renfe_without_document_is_finished_by_the_user():
    done, said, scripts = renfe(RenfeShop("9 de febrero · 07:27 - 10:50 Total Precio total 31,12€"), person=ANA)
    assert done and "Falta el documento" in said and "no coincide con tu plan" in said
    assert "traveller-data-submit-button" not in scripts


@pytest.mark.parametrize("text, parts", [("García", ("García", "")), ("García López", ("García", "López")),
                                         ("de la Fuente Ruiz", ("de la Fuente", "Ruiz")),
                                         ("García de la Torre", ("García", "de la Torre"))])
def test_surnames(text, parts):
    assert surnames(text) == parts


@pytest.mark.parametrize("text, reason", [
    ("mar 9 feb 06:40 09:45 Total 48€", None), ("9 de febrero 06:40 09:45 Total 48€", None),
    ("09/02/2027 06:40 09:45 Total 48€", None), ("06:40 09:45 Total 48€", None),
    ("mié 10 feb 06:40 09:45 Total 48€", "fecha"), ("11/02/2027 06:40 09:45 Total 48€", "fecha"),
    ("9 feb 06:40 09:45 2 adultos Total 48€", "2 viajeros y tu plan 1"),
    ("9 feb 1 adulto 06:40 09:45 Total 48€", None)])
def test_the_basket_date_and_travellers_are_checked(monkeypatch, text, reason):
    monkeypatch.setattr(checkout, "USER_SECONDS", 50)
    shop = Shop(ALL[3:], text)
    done, said = run(shop, legs={"out": LEG})
    pressed = any("press(byId('e2e_validate-button'))" in s for s in shop.scripts)
    if reason:
        assert not done and reason in said and not pressed
    else:
        assert done and pressed


def test_a_missing_traveller_name_stops_the_basket(monkeypatch):
    monkeypatch.setattr(checkout, "USER_SECONDS", 50)
    shop = Shop(ALL[3:], "9 feb Ana 06:40 09:45 Total 96€")
    done, said = run(shop, travellers=[ANA, {**ANA, "name": "Luis"}], total_cents=9600)
    assert not done and "faltan estos viajeros: Luis" in said


def test_renfe_warns_about_another_date_or_traveller_count():
    done, said, _ = renfe(RenfeShop("10 de febrero · 06:27 - 09:50 Total Precio total 31,12€"))
    assert done and "La fecha del carrito no es la de tu plan" in said
    shop = RenfeShop()
    real = shop.ask

    def two(script):
        return 2 if "startsWith('complete-')).length" in script else real(script)

    shop.ask = two
    done, said, scripts = renfe(shop)
    assert "pide los datos de 2 viajeros y tu plan tiene 1" in said and "error-terms" not in scripts


LUIS = {"name": "Luis", "surname": "Pérez", "email": "luis@example.com", "phone": "+34611111111",
        "document_type": "dni", "document": "00000000T", "region": "Madrid", "card_number": "FN-2"}


def test_ouigo_fills_every_traveller_with_their_own_discount():
    ana = {**ANA, "document_type": "nie", "document": "X0000000T", "region": "Baleares", "card_number": "FN-1"}
    shop = Shop(ALL, "06:40 Madrid 09:45 2 adultos Total 96€")
    done, said = run(shop, travellers=[ana, LUIS], total_cents=9600, cards=True)
    names = next(s for s in shop.scripts if "const values" in s)
    cards = [s for s in shop.scripts if "communityCode" in s]
    assert done and '"passengers.adults.1.firstName": "Luis"' in names and '"passengers.adults.1.lastName": "P\\u00e9rez"' in names
    assert "passengers.adults.0.firstName" not in names and "isCustomer', true" in " ".join(shop.scripts)
    assert len(cards) == 2 and "adult-1_" in cards[0] and "adult-2_" in cards[1]
    assert all(f'"{text}"' in cards[1] for text in ("DNI espa\\u00f1ol", "00000000T", "madrid", "FN-2"))
    assert "Los datos del descuento ya están" in said


def test_ouigo_stops_when_a_second_traveller_is_missing_discount_data():
    shop = Shop(ALL, user=("contacts",))
    shop.absent = ["comunidad autónoma"]
    done, said = run(shop, travellers=[ANA, LUIS], total_cents=9600, cards=True)
    assert "Completa en Chrome los datos del descuento: comunidad autónoma." in said
    assert not any("acknowledged" in s for s in shop.scripts)


def test_ouigo_round_trip_adds_the_extras_of_each_way():
    back = ["/es-ES/options/inbound", "/es-ES/seat-map/inbound/0"]
    paths = [*ALL[:3], *back, *ALL[3:]]
    shop = Shop(paths, "06:40 Madrid 09:45 18:00 21:00 Total 96€")
    done, said = run(shop, total_cents=9600, times=["06:40", "09:45", "18:00", "21:00"],
                     extras={"out": [FLEX], "back": [{**FLEX, "code": "FXBACK"}]})
    scripts = " ".join(shop.scripts)
    assert done and "e2e_options_FLEX_toggle" in scripts and "e2e_options_FXBACK_toggle" in scripts


PAIR = [DNI, {**LUIS, "document_type": "nie", "document": "X0000000T"}]


def test_renfe_adds_travellers_and_fills_each_form():
    shop = RenfeShop()
    real = shop.ask
    shop.ask = lambda script: 2 if "startsWith('complete-')).length" in script else real(script)
    done, said, scripts = renfe(shop, group=PAIR, total=6224, discounts=[None, None])
    assert scripts.count("press(pick('persona-button'))") == 1 and scripts.count("press(pick('addPersonsSidebarButton'))") == 1
    assert '["A"].every' in scripts and scripts.count("[0]);") == 2 and '"Luis"' in scripts and "X0000000T" in scripts
    assert scripts.count("press(pick('traveller-data-submit-button'))") == 2
    assert "0023" in scripts and "0021" in scripts
    assert "pide los datos" not in said and "esperaba 62,24" in said


def test_renfe_fills_the_discount_of_each_traveller():
    family = {"region": "Cataluña", "birth": "1990-03-01", "card_number": "FN-2"}
    group = [DNI, {**PAIR[1], **family}]
    done, said, scripts = renfe(RenfeShop(), group=group, discounts=[None, "familia-general"])
    assert "He añadido el descuento de familia numerosa de Luis." in said
    assert "startsWith('footer-'))[1]" in scripts and "startsWith('footer-'))[0]" not in scripts
    assert "put('documentNumber', \"FN-2\")" in scripts


def test_renfe_fills_the_golden_card_of_a_traveller():
    person = {**DNI, "card_number": "123456789"}
    done, said, scripts = renfe(RenfeShop(), person, card="dorada")
    assert "He añadido la Tarjeta Dorada." in said
    assert "put('cardNumber', \"123456789\")" in scripts and "press(pick('tarjetasYPromociones'))" in scripts


def test_renfe_stops_at_the_traveller_without_a_document():
    group = [DNI, {**LUIS, "document": None, "document_type": None}]
    done, said, scripts = renfe(RenfeShop(), group=group, discounts=[None, None])
    assert "Falta el documento de Luis" in said and "error-terms" not in scripts
    assert scripts.count("press(pick('traveller-data-submit-button'))") == 1 and "buyerId" not in scripts


def test_renfe_asks_for_the_travellers_when_the_page_has_no_such_button(monkeypatch):
    shop = RenfeShop(user=("/search",))
    shop.paths = [RENFE[0], RENFE[-1]]
    real = shop.ask
    shop.ask = lambda script: False if "persona-button" in script else real(script)
    done, said, scripts = renfe(shop, group=PAIR, discounts=[None, None])
    assert "Pon 2 viajeros en Chrome" in said and "press(button(/^Buscar billetes/))" not in scripts


def test_renfe_leaves_the_seats_of_several_travellers_to_the_user():
    done, said, scripts = renfe(RenfeShop(user=("customize",)), group=PAIR, extras=[PLACE], seat="ventana",
                                discounts=[None, None])
    assert "Añade en Chrome: los asientos" in said and "seat-card-button" not in scripts


BACK = Leg("03070", date(2027, 2, 14), "18:00", "21:23", "Básico")
TWO_WAYS = ["/coext/search", "/coext/search/results/outbound", "/coext/search/results/inbound",
            "/coext/search/enhance-flexibility", "/coext/search/customize-travel", "/coext/search/review-and-pay"]


def renfe_round(shop, text=None, **order):
    said, clock = [], iter(range(10**6))
    data = {"travellers": [DNI], "total_cents": 6224, "times": [], "extras": {}, "legs": {"out": LEG, "back": BACK}}
    done = Renfe(shop, Order(**{**data, **order}), said.append, lambda seconds: None, lambda: next(clock)).run()
    return done, " ".join(said), "\n".join(shop.scripts)


def round_shop(text="9 de febrero · 06:27 - 09:50 14 de febrero · 18:00 - 21:23 Total Precio total 62,24€"):
    shop = RenfeShop(text)
    shop.paths = list(TWO_WAYS)
    return shop


def test_renfe_round_trip_picks_both_trains_in_one_booking():
    shop = round_shop()
    done, said, scripts = renfe_round(shop)
    assert done and "|03063|" in scripts and "|03070|" in scripts and "|2027-02-14T18:00|" in scripts
    assert "radio-departure" not in scripts and "están bien: 62,24" in said
    assert said.count("He elegido el tren de las") == 2 and "Pagar con Tarjeta" in said


def test_renfe_round_trip_checks_the_return_train_in_the_review():
    shop = round_shop("9 de febrero · 06:27 - 09:50 15 de febrero · 18:00 - 21:23 Total Precio total 62,24€")
    done, said, scripts = renfe_round(shop)
    assert done and "14/02/2027" in said and "error-terms" not in scripts


def test_renfe_round_trip_leaves_the_extras_to_the_user():
    shop = round_shop()
    done, said, scripts = renfe_round(shop, extras={"back": [PET]})
    assert "Añade en Chrome: Mascota" in said


def test_a_round_trip_basket_needs_both_dates(monkeypatch):
    monkeypatch.setattr(checkout, "USER_SECONDS", 50)
    legs = {"out": LEG, "back": BACK}
    shop = Shop(ALL[3:], "mar 9 feb 06:40 09:45 dom 15 feb 18:00 21:00 Total 96€")
    done, said = run(shop, legs=legs, total_cents=9600, times=["06:40", "09:45", "18:00", "21:00"])
    assert not done and "14/02/2027" in said
    shop = Shop(ALL[3:], "mar 9 feb 06:40 09:45 dom 14 feb 18:00 21:00 Total 96€")
    assert run(shop, legs=legs, total_cents=9600, times=["06:40", "09:45", "18:00", "21:00"])[0]


def test_missing_text_names_the_ids_and_the_step():
    from trenes.checkout import missing_text

    assert missing_text("return !!byName('a.b') && !!byId('go') && !!byId('go');", "contacts") == (
        "Falta «a.b», «go» en el paso «contacts».")
    assert missing_text("return true;", "") == "No se cumple la condición esperada."
