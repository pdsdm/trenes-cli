from datetime import date

import pytest

from trenes.core.errors import UsageError
from trenes.planning import planner
from trenes.storage import store

from .helpers import call, make_plan, trip


def test_plan_name_ignores_case(opened):
    make_plan()
    call("marcar", "feb", "--viaje", "1", "--estado", "pagado")
    with pytest.raises(UsageError, match="ya existe"):
        make_plan(name="Feb")
    with pytest.raises(UsageError, match="pagadas"):
        make_plan("--reemplazar", name="FEB")
    assert trip()["bookings"][0]["state"] == "paid"


def test_paid_outbound_leaves_the_return_free(opened, market):
    make_plan()
    call("editar", "feb", "--viaje", "1", "--ida", "renfe:18:00")
    call("marcar", "feb", "--viaje", "1", "--tramo", "ida", "--estado", "pagado")
    market["back"] = 4500
    call("actualizar", "feb")
    item = trip()
    assert [(b["state"], b["total_cents"]) for b in item["bookings"]] == [("paid", 6000), ("planned", 4500)]
    call("editar", "feb", "--viaje", "1", "--vuelta", "renfe:18:00")
    assert trip()["bookings"][1]["operator"] == "renfe"
    with pytest.raises(UsageError, match="No se puede cambiar"):
        call("editar", "feb", "--viaje", "1", "--ida", "auto")


def test_failed_search_keeps_the_trains(opened, market):
    make_plan()
    call("editar", "feb", "--viaje", "1", "--ida", "renfe:18:00")
    market["renfe"] = "upstream_unavailable"
    result = call("actualizar", "feb")
    assert "uso los precios anteriores" in result.output
    assert trip()["bookings"][0]["operator"] == "renfe"
    with pytest.raises(UsageError, match="no se ha podido comprobar"):
        call("comprar", "feb", "--viaje", "1", "--si", "--sin-esperar")


def test_arrival_limit(market):
    make_plan("--llega-antes", "21:30")
    assert all(b["operator"] == "renfe" for t in store.load_plan("feb")["trips"] for b in t["bookings"])


@pytest.mark.parametrize("extra", [(), ("--sin-maximo",)])
def test_late_train_cannot_be_chosen(opened, extra):
    make_plan("--llega-antes", "21:30")
    call("marcar", "feb", "--viaje", "1", "--tramo", "ida", "--estado", "pagado", "--localizador", "X1")
    before = store.load_plan("feb")
    for n, leg in (("2", "--ida"), ("2", "--vuelta")):
        with pytest.raises(UsageError, match="llega a las 22:00 y el límite es 21:30"):
            call("editar", "feb", "--viaje", n, leg, "ouigo:19:00", *extra)
    assert store.load_plan("feb") == before


def chosen_plan(**rules):
    make_plan()
    doc = store.load_plan("feb")
    doc.update(rules)
    return doc, doc["trips"][0]


def test_next_day_arrival_is_late(opened):
    doc, item = chosen_plan(arrive_by="23:00")
    train = item["trains"]["out"][0]
    train["arrival"] = "2027-02-06T00:30:00+01:00"
    with pytest.raises(UsageError, match="llega el sáb 6 feb a las 00:30 y el límite es vie 5 feb a las 23:00"):
        planner.pin(doc, item, "out", train["key"], no_limit=True)
    assert not item["pins"]


def test_train_with_changes_cannot_be_chosen_in_a_direct_plan(opened):
    doc, item = chosen_plan(direct=True)
    train = item["trains"]["out"][0]
    train["changes"] = 1
    with pytest.raises(UsageError, match="tiene transbordo y el plan es solo de trenes directos"):
        planner.pin(doc, item, "out", train["key"], no_limit=True)


@pytest.mark.parametrize("extra, accepted", [((), False), (("--sin-maximo",), True)])
def test_price_rise_on_refresh_respects_the_limit(opened, market, extra, accepted):
    make_plan("--max", "55")
    call("marcar", "feb", "--viaje", "2", "--estado", "pagado", "--localizador", "X1")
    paid = trip(n=2)["bookings"]
    call("editar", "feb", "--viaje", "1", "--ida", "ouigo:19:00", *extra)
    market["out"] = 7000
    output = " ".join(call("actualizar", "feb").output.split())
    assert planner.is_complete(trip()) == accepted
    why = planner.problem(store.load_plan("feb"), trip(), "out")
    assert why == (None if accepted else "tu tren elegido cuesta 70,00\u00a0€ y supera el máximo")
    assert ("pendiente" in output) and trip(n=2)["bookings"] == paid


def test_paid_trip_cannot_be_skipped(opened):
    make_plan()
    call("marcar", "feb", "--viaje", "1", "--estado", "pagado")
    with pytest.raises(UsageError, match="No se puede saltar"):
        call("editar", "feb", "--viaje", "1", "--saltar")


def test_mejor_cuenta_pagos_reales(train, market):
    make_plan()
    doc = store.load_plan("feb")
    item = doc["trips"][0]
    for sentido in planner.directions(item):
        dia = date.fromisoformat(item[sentido])
        item["trains"][sentido] = [
            train(op, dia, "18:00", "21:00", precio).to_dict()
            for op, precio in [("iryo", 1900), ("ouigo", 2000)]
        ]
    planner.choose(doc, item)
    assert [b["operator"] for b in item["bookings"]] == ["ouigo"]
