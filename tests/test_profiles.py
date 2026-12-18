import json
from datetime import date

import pytest
from typer.testing import CliRunner

from trenes import cli, store
from trenes.errors import UsageError


def call(*args):
    return CliRunner().invoke(cli.app, list(args), catch_exceptions=False)


def flat(result):
    return " ".join(result.output.split())


@pytest.fixture(autouse=True)
def feb(market):
    call("personas", "añadir", "ana", "--nombre", "A", "--apellidos", "B", "--descuento", "especial")
    call("plan", "Madrid", "Barcelona", "--ida", "vie@tarde", "--vuelta", "dom@tarde", "--mes", "febrero", "--para", "ana",
         "--max", "80", "--prefiere", "precio", "--llega-antes", "23:00", "--directo", "--operadores", "renfe,ouigo",
         "--nombre", "feb")


def outs(name):
    return [t["out"] for t in store.load_plan(name)["trips"]]


def test_next_month_has_the_same_options(feb):
    call("perfiles", "guardar", "casa", "feb")
    call("marcar", "feb", "--viaje", "1", "--estado", "pagado")
    before = store.load_plan("feb")
    call("perfiles", "usar", "casa")
    after = store.load_plan("casa-2027-03")
    assert outs("casa-2027-03") == ["2027-03-05", "2027-03-12", "2027-03-19", "2027-03-26"]
    for key in ("origin", "destination", "out", "back", "people", "adults", "cards", "max_price_cents", "prefer", "operators",
                "direct", "arrive_by", "profile"):
        assert after[key] == before[key], key
    assert store.load_plan("feb") == before and before["trips"][0]["bookings"][0]["state"] == "paid"
    assert all(b["state"] == "planned" for t in after["trips"] for b in t["bookings"]) and "watch" not in after
    call("perfiles", "usar", "CASA")
    assert outs("casa-2027-04")[0] == "2027-04-02"


def test_planned_weeks_are_not_repeated(feb):
    call("perfiles", "guardar", "casa", "feb")
    with pytest.raises(UsageError, match="ya están en: feb"):
        call("perfiles", "usar", "casa", "--mes", "febrero")
    doc = store.load_plan("feb")
    doc["trips"] = doc["trips"][:2]
    doc["trips"][1]["out"] = "2027-02-11"
    store.save_plan(doc)
    call("perfiles", "usar", "casa", "--mes", "febrero")
    assert outs("casa-2027-02") == ["2027-02-19", "2027-02-26"]


def test_old_profiles_continue_this_month(feb, monkeypatch):
    call("perfiles", "guardar", "casa", "feb")
    monkeypatch.setattr("trenes.schedule.today", lambda: date(2027, 5, 10))
    call("perfiles", "usar", "casa")
    assert outs("casa-2027-05") == ["2027-05-14", "2027-05-21", "2027-05-28"]


def test_december_continues_in_january(feb):
    call("perfiles", "guardar", "casa", "feb")
    call("perfiles", "usar", "casa", "--mes", "2027-12", "--nombre", "navidad")
    call("perfiles", "usar", "casa")
    assert outs("casa-2028-01")[0] == "2028-01-07"


def test_current_discount_and_missing_person(feb):
    call("perfiles", "guardar", "casa", "feb")
    call("personas", "añadir", "ana", "--nombre", "A", "--apellidos", "B", "--descuento", "ninguno")
    call("perfiles", "usar", "casa")
    assert store.load_plan("casa-2027-03")["cards"] == [None]
    call("personas", "quitar", "ana")
    with pytest.raises(UsageError, match="ana"):
        call("perfiles", "usar", "casa")


def test_travellers_without_names_keep_their_discounts(feb):
    call("plan", "Madrid", "Barcelona", "--ida", "vie", "--mes", "febrero", "--descuento", "ninguno,dorada", "--nombre", "two")
    call("perfiles", "guardar", "two", "two")
    call("perfiles", "usar", "two")
    doc = store.load_plan("two-2027-03")
    assert (doc["adults"], doc["cards"], doc["back"]) == (2, [None, "dorada"], None)


def test_budget_and_target_are_shown(feb):
    call("perfiles", "guardar", "casa", "feb", "--presupuesto", "1", "--objetivo", "30")
    text = flat(call("perfiles", "usar", "casa"))
    assert "trenes optimizar casa-2027-03 --presupuesto 1`" in text
    assert "trenes vigilar casa-2027-03 --objetivo 30`" in text
    call("perfiles", "guardar", "casa", "feb", "--presupuesto", "900.5")
    text = flat(call("perfiles", "usar", "casa"))
    assert "Presupuesto: 900,50 €. Quedan" in text and "vigilar" not in text


def test_list_and_remove(feb):
    assert "No hay perfiles" in call("perfiles", "lista").output
    call("perfiles", "guardar", "casa", "feb", "--presupuesto", "250")
    text = flat(call("perfiles", "lista"))
    assert text.startswith("casa: ") and "ida vie 14:00-21:00, vuelta dom 14:00-21:00, ana, presupuesto 250,00 €" in text
    assert list(json.loads(call("perfiles", "lista", "--json").output)) == ["casa"]
    call("perfiles", "quitar", "casa")
    assert store.profiles() == {} and store.plan_names() == ["feb"]
    with pytest.raises(UsageError, match="ningún perfil"):
        call("perfiles", "usar", "casa")
