import copy
import json

import pytest

from trenes.core.errors import UsageError
from trenes.planning import planner
from trenes.storage import store

from .helpers import call, make_plan, trip


def test_budget_changes_only_the_pending_leg(opened, market):
    make_plan()
    call("editar", "feb", "--viaje", "1", "--ida", "renfe:18:00")
    call("marcar", "feb", "--viaje", "1", "--tramo", "ida", "--estado", "pagado", "--localizador", "X1")
    for n in ("2", "3", "4"):
        call("editar", "feb", "--viaje", n, "--saltar")
    market["back"] = 2500
    call("actualizar", "feb")
    paid = trip()["bookings"][0]
    result = json.loads(call("optimizar", "feb", "--presupuesto", "90", "--aplicar", "--json").output)
    assert (result["locked_cents"], result["total_cents"], result["fits"]) == (6000, 8500, True)
    assert [list(t["trains"]) for t in result["trips"]] == [["back"]]
    assert trip()["bookings"][0] == paid and planner.total(trip()) == 8500


def test_budget_is_applied_and_can_be_repeated(opened):
    make_plan()
    before = copy.deepcopy(store.load_plan("feb"))
    assert json.loads(call("optimizar", "feb", "--presupuesto", "360", "--json").output)
    assert store.load_plan("feb") == before
    call("optimizar", "feb", "--presupuesto", "480", "--aplicar")
    call("optimizar", "feb", "--presupuesto", "360", "--aplicar")
    assert sum(planner.total(t) for t in store.load_plan("feb")["trips"]) <= 36000
    result = call("optimizar", "feb", "--presupuesto", "10")
    assert result.exit_code == 1 and "No cabe" in result.output
    assert "Pagos" in call("comparar", "feb").output


def test_unchecked_iryo_is_not_a_saving(opened):
    make_plan("--operadores", "iryo")
    result = call("optimizar", "feb", "--presupuesto", "100")
    assert "Iryo sin consultar" in result.output and "0 de 4 viajes" in result.output
    assert "Sobran" not in result.output and "Cabe en" not in result.output
    data = json.loads(call("optimizar", "feb", "--presupuesto", "100", "--json").output)
    assert (data["fits"], data["complete"], data["applied"]) == (None, False, False)
    assert data["coverage"] == {"trips": 4, "priced": 0}
    assert data["missing"][0]["directions"] == ["out", "back"]
    assert "Subtotal" in call("comparar", "feb").output


def test_partial_budget_needs_acceptance(opened):
    make_plan()
    call("marcar", "feb", "--viaje", "1", "--estado", "pagado", "--localizador", "X1")
    doc = store.load_plan("feb")
    doc["trips"][3].update(trains={"out": [], "back": []}, bookings=[])
    planner.save(doc)
    paid = trip()["bookings"]
    with pytest.raises(UsageError, match=r"viaje 4 \(ida: Iryo sin consultar; vuelta: Iryo sin consultar\).*--parcial"):
        call("optimizar", "feb", "--presupuesto", "400", "--aplicar")
    assert store.load_plan("feb") == doc
    with pytest.raises(UsageError, match="--aplicar"):
        call("optimizar", "feb", "--presupuesto", "400", "--parcial")
    data = json.loads(call("optimizar", "feb", "--presupuesto", "400", "--aplicar", "--parcial", "--json").output)
    assert data["applied"] and data["coverage"] == {"trips": 4, "priced": 3}
    assert trip()["bookings"] == paid and trip(n=2)["pins"] and not trip(n=4)["bookings"]
    result = call("optimizar", "feb", "--presupuesto", "10")
    assert result.exit_code == 1 and "Solo los viajes con precio cuestan" in " ".join(result.output.split())
