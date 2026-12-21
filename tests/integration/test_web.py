import http.client
import json
import threading
from pathlib import Path

import pytest

from trenes import web
from trenes.storage import history, store

FIXTURES = Path(__file__).parents[1] / "fixtures" / "plans"


def saved(file: str, name: str) -> str:
    doc = json.loads((FIXTURES / f"{file}.json").read_text(encoding="utf-8"))
    doc["name"] = name
    store.save_plan(doc)
    return name


@pytest.fixture
def plans():
    saved("first", "primero")
    saved("cards", "tarjetas")
    saved("watch", "avisos")
    return ["primero", "tarjetas", "avisos"]


@pytest.fixture
def running():
    server = web.make_server(0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


def get(server, path: str, host: str | None = None) -> tuple[int, str]:
    port = server.server_address[1]
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    connection.putrequest("GET", path, skip_host=True)
    connection.putheader("Host", host or f"127.0.0.1:{port}")
    connection.endheaders()
    response = connection.getresponse()
    body = response.read().decode("utf-8")
    connection.close()
    return response.status, body


def test_server_listens_only_on_loopback(running):
    assert running.server_address[0] == "127.0.0.1"


def test_plan_list_shows_each_plan(running, plans):
    status, body = get(running, "/")
    assert status == 200
    for name in plans:
        assert f'href="/planes/{name}"' in body


def test_empty_list_says_how_to_create_a_plan(running):
    status, body = get(running, "/")
    assert status == 200
    assert "No hay planes" in body


def test_plan_page_shows_trips_budget_and_commands(running, plans):
    status, body = get(running, "/planes/primero")
    assert status == 200
    assert "Viajes" in body
    assert "Presupuesto" in body
    assert "trenes comprar primero" in body
    assert "trenes editar primero --viaje 1 --ida SERVICIO" in body


def test_plan_page_has_no_forms_or_buttons(running, plans):
    _, body = get(running, "/planes/primero")
    assert "<form" not in body
    assert "<button" not in body
    assert "<script" not in body


def test_plan_page_lists_purchase_state(running, plans):
    doc = store.load_plan("primero")
    doc["trips"][0]["bookings"] = [{"operator": "ouigo", "trains": {"out": doc["trips"][0]["bookings"][0]["trains"]["out"]},
                                    "total_cents": 9000, "state": "paid", "locator": "ABC123", "updated": None}]
    store.save_plan(doc)
    status, body = get(running, "/planes/primero")
    assert status == 200
    assert "pagado ABC123" in body


def test_calendar_shows_trips_in_the_month(running, plans):
    status, body = get(running, "/planes/primero/calendario?mes=2027-02")
    assert status == 200
    assert "Febrero 2027" in body
    assert "Viaje 1" in body
    assert "trenes precios ORIGEN DESTINO --mes febrero" in body


def test_calendar_defaults_to_the_first_trip_month(running, plans):
    status, body = get(running, "/planes/primero/calendario")
    assert status == 200
    assert "Febrero 2027" in body


def test_calendar_rejects_a_bad_month(running, plans):
    status, body = get(running, "/planes/primero/calendario?mes=febrero")
    assert status == 400
    assert "AAAA-MM" in body


def test_history_needs_saved_prices(running, plans):
    status, body = get(running, "/planes/primero/historial")
    assert status == 400
    assert "Todavía no hay precios guardados" in body


def test_history_shows_saved_prices(running, plans):
    history.record_plan(store.load_plan("primero"))
    status, body = get(running, "/planes/primero/historial")
    assert status == 200
    assert "Primero" in body
    assert "Viaje 1" in body


def test_history_rejects_a_trip_that_is_not_a_number(running, plans):
    status, _ = get(running, "/planes/primero/historial?viaje=uno")
    assert status == 400


def test_alternatives_ask_before_searching(running, plans, monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("the page must not search without calcular=1")

    monkeypatch.setattr(web.alternatives, "look_for_changes", fail)
    status, body = get(running, "/planes/primero/alternativas")
    assert status == 200
    assert "trenes cambios primero" in body
    assert "Buscar fechas cercanas" in body


def test_alternatives_search_when_asked(running, plans, market):
    status, body = get(running, "/planes/primero/alternativas?calcular=1")
    assert status == 200
    assert "Viaje 1" in body


def test_unknown_plan_is_an_error_page(running, plans):
    status, body = get(running, "/planes/no-existe")
    assert status == 400
    assert "No hay ningún plan" in body


def test_unknown_page_is_not_found(running, plans):
    status, body = get(running, "/planes/primero/comprar")
    assert status == 404
    assert "No encontrado" in body


def test_foreign_host_is_rejected(running, plans):
    status, body = get(running, "/", host="evil.example:80")
    assert status == 403
    assert "Host no permitido" in body


def test_rebinding_style_host_is_rejected(running, plans):
    status, _ = get(running, "/planes/primero", host="127.0.0.1.evil.example")
    assert status == 403


def test_missing_host_is_rejected(running, plans):
    port = running.server_address[1]
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    connection.putrequest("GET", "/", skip_host=True)
    connection.endheaders()
    response = connection.getresponse()
    response.read()
    connection.close()
    assert response.status == 403


def test_localhost_is_accepted(running, plans):
    status, _ = get(running, "/", host=f"localhost:{running.server_address[1]}")
    assert status == 200


def test_post_is_not_supported(running, plans):
    port = running.server_address[1]
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    connection.request("POST", "/planes/primero", body=b"x")
    response = connection.getresponse()
    response.read()
    connection.close()
    assert response.status == 501


def test_text_is_escaped(running, plans, monkeypatch):
    monkeypatch.setattr(web.planner, "problem", lambda plan, trip, direction: "<b>roto</b>")
    doc = store.load_plan("primero")
    doc["trips"][0]["trains"]["out"] = []
    store.save_plan(doc)
    _, body = get(running, "/planes/primero")
    assert "<b>roto</b>" not in body
    assert "&lt;b&gt;roto&lt;/b&gt;" in body
