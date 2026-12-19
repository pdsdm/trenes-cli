from datetime import date, datetime, timedelta, timezone

import pytest

from trenes import purchase
from trenes.core.errors import UsageError
from trenes.core.stations import resolve
from trenes.operators import iryo
from trenes.planning import planner
from trenes.storage import store

from .helpers import call, make_plan, trip

MADRID, BARCELONA = resolve("Madrid"), resolve("Barcelona")


def test_changed_card_needs_a_refresh(opened):
    call("personas", "añadir", "ana", "--nombre", "A", "--apellidos", "B", "--descuento", "especial")
    make_plan("--para", "ana")
    call("personas", "añadir", "ana", "--nombre", "A", "--apellidos", "B", "--descuento", "ninguno")
    with pytest.raises(UsageError, match="Ha cambiado el descuento"):
        call("comprar", "feb", "--viaje", "1", "--si", "--sin-esperar")
    call("actualizar", "feb")
    assert store.load_plan("feb")["cards"] == [None]
    call("personas", "quitar", "ana")
    with pytest.raises(UsageError, match="ya no está"):
        call("comprar", "feb", "--viaje", "1", "--si", "--sin-esperar")
    assert opened == []


def iryo_plan(hours):
    make_plan()
    doc = store.load_plan("feb")
    item = doc["trips"][0]
    for direction, (a, b) in {"out": (MADRID, BARCELONA), "back": (BARCELONA, MADRID)}.items():
        day = date.fromisoformat(item[direction])
        train = iryo.make_train(a, b, day, datetime(2027, 1, 1, 18).time(), datetime(2027, 1, 1, 21).time(), 1000, 1)
        train.fetched_at = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        planner.set_iryo(doc, item, direction, [train])
    planner.save(doc)


def test_old_iryo_price_stops_the_purchase(opened):
    iryo_plan(hours=72)
    assert "Precio de Iryo antiguo en: 1" in call("ver", "feb").output
    with pytest.raises(UsageError, match="hace 3 días"):
        call("comprar", "feb", "--viaje", "1", "--si", "--sin-esperar")
    assert opened == []


def test_recent_iryo_price_is_accepted(opened):
    iryo_plan(hours=1)
    call("comprar", "feb", "--viaje", "1", "--si", "--sin-esperar")
    assert len(opened) == 1 and "iryo.eu" in opened[0]


def test_return_can_be_bought_after_the_outbound_day(opened, monkeypatch):
    make_plan()
    call("editar", "feb", "--viaje", "1", "--ida", "renfe:18:00")
    call("marcar", "feb", "--viaje", "1", "--tramo", "ida", "--estado", "pagado")
    monkeypatch.setattr("trenes.core.schedule.today", lambda: date(2027, 2, 6))
    call("comprar", "feb", "--viaje", "1", "--si", "--sin-esperar")
    assert len(opened) == 1 and "outboundDate=2027-02-07" in opened[0]


def test_declined_price_does_not_change_the_plan(opened, market):
    make_plan()
    market["out"] = 5900
    call("comprar", "feb", input="s\nn\ns\np\n\nn\nn\n")
    first = trip()
    trains = purchase.trains_of(first, first["bookings"][0])
    assert sum(t.cheapest.total_cents for t in trains.values()) == first["bookings"][0]["total_cents"] == 9000


def test_two_bookings_of_one_operator_can_be_marked(opened):
    make_plan("--operadores", "renfe", name="cruce", month="enero", back="lun")
    call("marcar", "cruce", "--viaje", "1", "--tramo", "ida", "--estado", "dudoso")
    call("marcar", "cruce", "--viaje", "1", "--tramo", "vuelta", "--estado", "pagado", "--localizador", "X1")
    assert [(b["state"], b["locator"]) for b in trip("cruce")["bookings"]] == [("unknown", None), ("paid", "X1")]


def test_later_arrival_stops_the_purchase(opened, market, monkeypatch):
    make_plan("--llega-antes", "22:00")
    doc = store.load_plan("feb")
    doc["arrive_by"] = "21:30"
    planner.save(doc)
    assert trip()["bookings"][0]["operator"] == "ouigo"
    with pytest.raises(UsageError, match="la ida llega a las 22:00 y el límite es 21:30"):
        call("comprar", "feb", "--viaje", "1", "--si", "--sin-esperar")
    assert opened == []


def open_trip(number=1):
    return call("comprar", "feb", "--viaje", str(number), "--si", "--sin-esperar")


def test_maximo_por_trayecto_aunque_el_total_no_cambie(market, opened):
    make_plan("--max", "50")
    assert planner.total(trip()) == 9000
    market.update(out=7000, back=2000)
    with pytest.raises(UsageError, match="máximo"):
        open_trip()
    assert not opened


def test_elegir_un_tren_no_anula_el_maximo_sin_aviso(opened):
    make_plan("--max", "50")
    with pytest.raises(UsageError, match="máximo"):
        call("editar", "feb", "--viaje", "1", "--ida", "renfe:18:00")
    open_trip()
    assert opened
    assert all(b["total_cents"] <= 5000 * len(b["trains"])
               for b in trip()["bookings"] if b["state"] == "opened")


def test_viaje_cero_no_abre_ninguna_compra(opened):
    make_plan()
    assert open_trip(0).exit_code == 2
    assert not opened


def test_no_abrir_segunda_compra_si_primera_sigue_abierta(opened):
    make_plan("--operadores", "renfe", month="enero", back="lun")
    assert len(trip()["bookings"]) == 2
    open_trip()
    assert len(opened) == 1
    with pytest.raises(UsageError, match="No hay compras"):
        open_trip()
    assert len(opened) == 1


def test_no_abrir_vuelta_por_defecto_si_falla_ida(market, opened):
    make_plan()
    assert call("editar", "feb", "--viaje", "1", "--ida", "renfe:18:00").exit_code == 0
    assert [b["operator"] for b in trip()["bookings"]] == ["renfe", "ouigo"]
    market["renfe"] = "blocked"
    call("comprar", "feb", "--viaje", "1", input="s\nn\n")
    assert not opened


def test_sin_maximo_acepta_el_tren_elegido(opened):
    make_plan("--max", "50")
    call("editar", "feb", "--viaje", "1", "--ida", "renfe:18:00", "--sin-maximo")
    assert [b["operator"] for b in trip()["bookings"]] == ["renfe", "ouigo"]
    open_trip()
    assert len(opened) == 1
