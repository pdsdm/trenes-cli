import json
import shutil
import subprocess
from datetime import date

import pytest

from trenes import checkout


class Page:
    def __init__(self, paths, total="36,45 €", wrong=(), picks=1, paid=None):
        self.paths, self.total, self.wrong, self.scripts = list(paths), total, list(wrong), []
        self.picks, self.paid = picks, paid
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
            return self.paid if self.paid and self.paths[0].endswith("payment") else self.total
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


def test_iryo_adds_the_pet_and_the_suitcase_and_continues():
    extras = [{"name": "Mascota", "covers": ["mascota"], "units": 1, "cents": 1000},
              {"name": "Maleta grande", "covers": ["maleta"], "units": 1, "cents": 1000}]
    page = Page(FLOW)
    done, said = run(page, order(extras=extras))
    assert done
    assert "He añadido: Mascota, Maleta grande." in said
    assert any('addon("out", "Mascota")' in s for s in page.scripts)
    assert any('addon("out", "Maleta")' in s for s in page.scripts)


def test_iryo_does_not_touch_the_extras_that_the_fare_includes():
    page = Page(FLOW)
    done, said = run(page, order(extras=[{"name": "Mascota", "covers": ["mascota"], "units": 1, "cents": 0}]))
    assert done and not any("addon(" in s for s in page.scripts)
    assert "Sin extras: he pulsado CONTINUAR." in said


def test_iryo_leaves_to_the_user_the_extras_it_cannot_add():
    page = Page(FLOW)
    extras = [{"name": "Menú de mercado", "covers": ["comida"], "units": 1, "cents": 1200},
              {"name": "Mascota", "covers": ["mascota"], "units": 2, "cents": 2000}]
    done, said = run(page, order(extras=extras))
    assert not done and page.paths[0] == "/es/booking/addons"
    assert "Añade en Chrome: Menú de mercado, Mascota. Después pulsa CONTINUAR y sigo yo." in said


def test_iryo_adds_the_extras_of_the_return_trip_in_its_own_side():
    made = order()
    made.legs["back"] = checkout.Leg("iryo", date(2027, 2, 11), "16:12", "18:08", "Inicial")
    made.extras = {"out": [], "back": [{"name": "Mascota", "covers": ["mascota"], "units": 1, "cents": 1000}]}
    page = Page(FLOW, picks=2)
    done, said = run(page, made)
    assert done and any('addon("in", "Mascota")' in s for s in page.scripts)
    assert not any('addon("out"' in s for s in page.scripts)


def test_iryo_tells_when_an_extra_is_not_on_the_page():
    class Absent(Page):
        def ask(self, script):
            return False if "addon(" in script else super().ask(script)

    extras = [{"name": "Mascota", "covers": ["mascota"], "units": 1, "cents": 1000}]
    done, said = run(Absent(FLOW), order(extras=extras))
    assert not done and "Añade en Chrome: Mascota. Después pulsa CONTINUAR y sigo yo." in said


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


def seat_extra(cents=500):
    return [{"name": "Selección de asiento", "covers": ["asiento"], "units": 1, "cents": cents}]


def test_iryo_picks_a_window_seat_when_asked():
    made = order(extras=seat_extra())
    made.seat = "ventana"
    made.total_cents = 4145
    page = Page(FLOW, total="36,45 €", paid="41,45 €")
    done, said = run(page, made)
    assert done and "He elegido un asiento de ventana." in said
    assert any('"AD".includes' in s for s in page.scripts)
    assert not any("ATENCIÓN" in s for s in said)


def test_iryo_picks_the_seat_of_each_way_in_a_round_trip():
    made = order(extras=seat_extra())
    made.legs["back"] = checkout.Leg("iryo", date(2027, 2, 11), "16:12", "18:08", "Inicial")
    made.seat = "pasillo"
    made.total_cents = 4145
    page = Page(FLOW, picks=2, total="36,45 €", paid="41,45 €")
    done, said = run(page, made)
    assert done
    script = next(s for s in page.scripts if '"BC".includes' in s)
    assert "seating-tabs-01-0" in script and "seating-tabs-01-1" not in script
    assert sum('"BC".includes' in s for s in page.scripts) == 2


def test_iryo_leaves_the_seat_to_the_user_when_no_side_is_chosen():
    page = Page(FLOW)
    made = order(extras=seat_extra())
    done, said = run(page, made)
    assert not done and page.paths[0] == "/es/booking/seating"
    assert "Elige el asiento en Chrome (Selección de asiento) y pulsa IR A PAGO. Después sigo yo." in said


def test_iryo_warns_when_the_payment_total_is_not_the_one_of_the_plan():
    made = order(extras=seat_extra())
    made.seat = "ventana"
    made.total_cents = 4145
    done, said = run(Page(FLOW, total="36,45 €", paid="50,00 €"), made)
    assert done and any(s.replace("\xa0", " ").startswith("ATENCIÓN: la página suma 50,00 €") for s in said)
