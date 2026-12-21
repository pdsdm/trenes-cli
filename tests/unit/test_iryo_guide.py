import json
import shutil
import subprocess
from datetime import date

import pytest

from trenes import checkout


class Page:
    def __init__(self, paths, total="36,45 €", wrong=(), picks=1):
        self.paths, self.total, self.wrong, self.scripts = list(paths), total, list(wrong), []
        self.picks = picks
        self.summary = True

    def ask(self, script):
        if script == "return location.pathname;":
            return self.paths[0]
        self.scripts.append(script)
        if "document.title" in script:
            return False
        if "ilsa-travel-summary')?.innerText" in script:
            return self.summary
        if "priceNumber" in script:
            return self.total
        if "filter(([id, value]) => !put(id, value))" in script:
            return self.wrong
        if "card.parentElement" in script:
            self.picks -= 1
        if "next()?.click()" in script or "next().click()" in script or "card.parentElement" in script and not self.picks:
            self.paths.pop(0)
        if "location.pathname.endsWith" in script and "return !" in script:
            return True
        return True


def order(document="12345678Z", fare="Inicial", extras=None):
    person = {"name": "Ana", "surname": "Prueba Ejemplo", "email": "ana@example.com", "phone": "600000000",
              "document_type": "dni", "document": document}
    return checkout.Order([person], 3645, ["06:09"], {"out": extras} if extras else {},
                          legs={"out": checkout.Leg("iryo", date(2027, 2, 5), "06:09", "09:25", fare)})


def run(page, made):
    said = []
    clock = iter(range(0, 10_000, 1))
    done = checkout.Iryo(page, made, said.append, sleep=lambda s: None, clock=lambda: next(clock)).run()
    return done, said


FLOW = ["/es/booking/travels", "/es/booking/addons", "/es/booking/passengers", "/es/booking/seating",
        "/es/booking/payment"]


def test_iryo_goes_from_the_train_to_the_payment_page():
    page = Page(FLOW)
    done, said = run(page, order())
    assert done and page.paths == ["/es/booking/payment"]
    assert said[0] == "He elegido el tren de las 06:09 con la tarifa Inicial."
    assert said[-1].startswith("Ya estás en el pago de Iryo")
    assert any('_PT_FLEX2-' in s and '-06:09' in s for s in page.scripts)
    assert any('"ilsa-purchaser-documentNumber": "12345678Z"' in s for s in page.scripts)
    assert not any("ATENCIÓN" in s for s in said)


def test_iryo_picks_the_column_of_the_fare():
    page = Page(FLOW)
    run(page, order(fare="Infinita Bistró"))
    assert any("_PI_GRFLEX2-" in s for s in page.scripts)
    assert any(json.dumps("INFINITA BISTRÓ") in s for s in page.scripts)


def test_iryo_without_a_document_stops_at_the_passengers():
    page = Page(FLOW)
    done, said = run(page, order(document=None))
    assert not done and page.paths[0] == "/es/booking/passengers"
    assert "Escribe en Chrome el tipo y el número de documento de: Ana." in said
    assert not any("documentNumber" in s for s in page.scripts)


def test_iryo_warns_when_the_total_is_different():
    _, said = run(Page(FLOW, total="40,00 €"), order())
    assert any(s.replace("\xa0", " ").startswith("ATENCIÓN: la página suma 40,00 €") for s in said)


def test_iryo_warns_when_the_summary_has_another_date():
    page = Page(FLOW)
    page.summary = "7 feb 2027 06:09 1 adulto"
    _, said = run(page, order())
    assert any(s.startswith("ATENCIÓN: La fecha del carrito") for s in said)


def luis(**changes):
    return {"name": "Luis", "surname": "Ensayo Muestra", "email": "l@example.com", "phone": "611111111",
            "document_type": "dni", "document": "87654321X", **changes}


def test_iryo_fills_every_traveller():
    page = Page(FLOW, total="72,90 €")
    made = order()
    made.travellers.append(luis())
    made.total_cents = 7290
    done, said = run(page, made)
    assert done
    fill = next(s for s in page.scripts if "ilsa-passenger-1-name" in s)
    assert '"ilsa-passenger-1-documentNumber": "87654321X"' in fill
    assert '"ilsa-passenger-1-firstSurname": "Ensayo"' in fill
    assert '"ilsa-purchaser-documentNumber": "12345678Z"' in fill
    assert "He rellenado los datos de los 2 viajeros y he aceptado las condiciones de Iryo." in said


def test_iryo_leaves_the_document_of_another_traveller_to_the_user():
    page = Page(FLOW)
    made = order()
    made.travellers.append(luis(document_type="nie", document="X1234567L"))
    made.total_cents = 3645
    done, said = run(page, made)
    assert not done and page.paths[0] == "/es/booking/passengers"
    assert "Escribe en Chrome el tipo y el número de documento de: Luis." in said
    assert not any("ilsa-passenger-1-documentNumber" in s for s in page.scripts)
    assert not any("next()?.click()" in s for s in page.scripts)


def test_iryo_guides_a_return_leg_booked_alone():
    made = order()
    made.legs = {"back": made.legs["out"]}
    page = Page(FLOW)
    done, said = run(page, made)
    assert done and said[0].startswith("He elegido el tren de las 06:09")


def test_iryo_extras_are_left_to_the_user():
    page = Page(FLOW)
    done, said = run(page, order(extras=[{"name": "Mascota", "covers": ["mascota"]}]))
    assert not done and page.paths[0] == "/es/booking/addons"
    assert "Añade en Chrome: Mascota. Después pulsa CONTINUAR y sigo yo." in said



@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_iryo_scripts_are_valid_javascript_with_the_shared_helpers():
    page = Page(FLOW)
    run(page, order())
    for script in page.scripts:
        code = "(async () => {" + checkout.HELPERS + script + "})"
        assert subprocess.run(["node", "--check", "-"], input=code, capture_output=True, text=True).returncode == 0


def test_iryo_picks_both_trains_of_a_round_trip():
    made = order()
    made.legs["back"] = checkout.Leg("iryo", date(2027, 2, 11), "16:12", "18:08", "Inicial")
    made.total_cents = 3645
    page = Page(FLOW, picks=2)
    done, said = run(page, made)
    assert done
    assert said[:2] == ["He elegido el tren de las 06:09 con la tarifa Inicial.",
                        "He elegido el tren de las 16:12 con la tarifa Inicial."]
    assert any("select-travel-outSchedule-cell" in s and "-06:09" in s for s in page.scripts)
    assert any("select-travel-inSchedule-cell" in s and "-16:12" in s for s in page.scripts)
    assert not any("ATENCIÓN" in s for s in said)


def test_iryo_lists_the_extras_of_both_ways_once():
    made = order(extras=[{"name": "Mascota", "covers": ["mascota"]}])
    made.extras["back"] = [{"name": "Mascota", "covers": ["mascota"]}]
    done, said = run(Page(FLOW), made)
    assert not done and "Añade en Chrome: Mascota. Después pulsa CONTINUAR y sigo yo." in said


def test_iryo_asks_for_the_family_data_that_is_missing():
    made = order()
    made.discounts = ["familia-especial"]
    page = Page(FLOW)
    done, said = run(page, made)
    assert not done and page.paths[0] == "/es/booking/passengers"
    assert "Escribe en Chrome el carné de familia numerosa de: Ana." in said


def test_iryo_sends_the_special_family_card_with_its_code():
    made = order()
    made.discounts = ["familia-especial"]
    made.travellers[0].update(card_number="55667788", region="Asturias", birth="1985-01-01")
    page = Page(FLOW)
    done, said = run(page, made)
    assert done
    fill = next(s for s in page.scripts if "FAMSdiscountCardId" in s)
    assert '"ilsa-passenger-0-FAMSdiscountCardId": "55667788"' in fill
    assert '"label": "Principado de Asturias"' in fill


def test_iryo_counts_the_kids_in_the_message_and_does_not_warn_about_the_estimate():
    made = order()
    made.kids = [{"name": "Nora", "surname": "Prueba Ejemplo", "group": "child", "birth": "15/03/2020"}]
    made.total_cents = 3620
    done, said = run(Page(FLOW), made)
    assert done
    assert "He rellenado los datos de los 2 viajeros y he aceptado las condiciones de Iryo." in said
    assert any(s.startswith("El total de Iryo con niños es 36,45") for s in [x.replace("\xa0", " ") for x in said])
    assert not any("ATENCIÓN" in s for s in said)
