import webbrowser
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from trenes import cli, planner, store
from trenes.cli import common
from trenes.errors import UsageError
from trenes.operators import iryo
from trenes.stations import resolve


@pytest.fixture(autouse=True)
def navegador(monkeypatch, market):
    enlaces = []
    monkeypatch.setattr(webbrowser, "open", lambda url: enlaces.append(url) or True)
    monkeypatch.setattr(common, "need_terminal", lambda command: None)
    return enlaces


def ejecutar(*args, entrada=None):
    try:
        return CliRunner().invoke(cli.app, list(args), input=entrada, catch_exceptions=False)
    except UsageError:
        return None


def plan(*args, mes="febrero", vuelta="dom"):
    resultado = ejecutar("plan", "Madrid", "Barcelona", "--ida", "vie", "--vuelta", vuelta,
                         "--mes", mes, "--nombre", "p", *args)
    assert resultado and resultado.exit_code == 0
    assert viaje()["bookings"]


def viaje():
    return store.load_plan("p")["trips"][0]


def abrir(numero=1):
    return ejecutar("comprar", "p", "--viaje", str(numero), "--si", "--sin-esperar")


def test_maximo_por_trayecto_aunque_el_total_no_cambie(market, navegador):
    plan("--max", "50")
    assert planner.total(viaje()) == 9000
    market.update(out=7000, back=2000)
    abrir()
    assert not navegador


def test_elegir_un_tren_no_anula_el_maximo_sin_aviso(navegador):
    plan("--max", "50")
    ejecutar("editar", "p", "--viaje", "1", "--ida", "renfe:18:00")
    abrir()
    assert all(b["total_cents"] <= 5000 * len(b["trains"])
               for b in viaje()["bookings"] if b["state"] == "opened")


def test_viaje_cero_no_abre_ninguna_compra(navegador):
    plan()
    abrir(0)
    assert not navegador


def test_no_abrir_segunda_compra_si_primera_sigue_abierta(navegador):
    plan("--operadores", "renfe", mes="enero", vuelta="lun")
    assert len(viaje()["bookings"]) == 2
    abrir()
    assert len(navegador) == 1
    abrir()
    assert len(navegador) == 1


def test_no_abrir_vuelta_por_defecto_si_falla_ida(market, navegador):
    plan()
    editar = ejecutar("editar", "p", "--viaje", "1", "--ida", "renfe:18:00")
    assert editar and editar.exit_code == 0
    assert [b["operator"] for b in viaje()["bookings"]] == ["renfe", "ouigo"]
    market["renfe"] = "blocked"
    ejecutar("comprar", "p", "--viaje", "1", entrada="s\nn\n")
    assert not navegador


def test_iryo_rechaza_destino_equivocado():
    texto = (Path(__file__).parent / "fixtures" / "iryo.txt").read_text(encoding="utf-8")
    madrid, barcelona, valencia = map(resolve, ("Madrid", "Barcelona", "Valencia"))
    dia = date(2027, 2, 5)
    assert iryo.page_problem(texto, madrid, barcelona, dia) is None
    assert iryo.page_problem(texto, madrid, valencia, dia) is not None


def test_mejor_cuenta_pagos_reales(train):
    plan()
    doc = store.load_plan("p")
    item = doc["trips"][0]
    for sentido in planner.directions(item):
        dia = date.fromisoformat(item[sentido])
        item["trains"][sentido] = [
            train(op, dia, "18:00", "21:00", precio).to_dict()
            for op, precio in [("iryo", 1900), ("ouigo", 2000)]
        ]
    planner.choose(doc, item)
    assert [b["operator"] for b in item["bookings"]] == ["ouigo"]


def test_sin_maximo_acepta_el_tren_elegido(navegador):
    plan("--max", "50")
    editar = ejecutar("editar", "p", "--viaje", "1", "--ida", "renfe:18:00", "--sin-maximo")
    assert editar and [b["operator"] for b in viaje()["bookings"]] == ["renfe", "ouigo"]
    abrir()
    assert len(navegador) == 1
