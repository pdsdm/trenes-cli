import copy
import json

import pytest

from trenes.core.errors import UsageError
from trenes.core.plans import VERSION
from trenes.storage import store

from .helpers import call

OLD = ("first", "cards", "watch")


@pytest.fixture
def saved(fixture, home):
    def write(name, change=lambda plan: None):
        plan = copy.deepcopy(fixture(f"plans/{name}"))
        change(plan)
        path = home / "plans" / "viejo.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(plan))
        return plan
    return write


@pytest.mark.parametrize("name", OLD)
def test_plans_of_earlier_versions_open_without_changes(saved, name):
    plan = saved(name)
    assert store.load_plan("viejo") == plan
    assert "19:00" in call("ver", "viejo").output
    assert "viejo" in call("planes").output
    assert store.load_plan("viejo") == plan


@pytest.mark.parametrize("name", OLD)
def test_plans_of_earlier_versions_work_in_every_command(saved, market, monkeypatch, name):
    from trenes.monitoring import notifications

    monkeypatch.setattr(notifications, "notify", lambda *text: True)
    saved(name)
    market["out"] = 2500
    assert json.loads(call("optimizar", "viejo", "--presupuesto", "400", "--json").output)["complete"]
    for command in (("actualizar", "viejo"), ("comparar", "viejo"), ("cambios", "viejo"), ("historial", "viejo"),
                    ("aconsejar", "viejo"), ("vigilar", "viejo", "--una-vez"), ("perfiles", "guardar", "casa", "viejo")):
        assert call(*command).exit_code == 0
    plan = store.load_plan("viejo")
    assert plan["trips"][0]["bookings"][0]["total_cents"] == 6500
    assert [t["out"] for t in plan["trips"]] == ["2027-02-05", "2027-02-12"]


def test_options_of_an_earlier_version_are_kept(saved):
    saved("watch")
    call("actualizar", "viejo")
    plan = store.load_plan("viejo")
    assert plan["trips"][1]["pins"]["out"].startswith("renfe:") and plan["trips"][1]["no_limit"] == ["out"]
    assert (plan["arrive_by"], plan["budget_cents"], plan["watch"]["target_cents"]) == ("23:00", 30000, 7000)


def test_a_plan_of_a_newer_version_is_reported_and_kept(saved, home):
    saved("cards", lambda plan: plan.update(version=VERSION + 1, trips={"new": "format"}))
    path = home / "plans" / "viejo.json"
    before = path.read_text()
    for command in (("ver", "viejo"), ("actualizar", "viejo")):
        with pytest.raises(UsageError, match="versión más nueva"):
            call(*command)
    assert path.read_text() == before


@pytest.mark.parametrize("change, field", [
    (lambda p: p.pop("version"), "version"),
    (lambda p: p.update(version="1"), "version"),
    (lambda p: p.pop("trips"), "trips"),
    (lambda p: p.update(adults=0), "adults"),
    (lambda p: p.update(operators="renfe"), "operators"),
    (lambda p: p.update(cards=[3]), "cards"),
    (lambda p: p["trips"][1].pop("skip"), r"trips\[2\].skip"),
    (lambda p: p["trips"][0].update(out="5 feb"), r"trips\[1\].out"),
    (lambda p: p["trips"][0]["trains"].pop("back"), r"trips\[1\].trains.back"),
    (lambda p: p["trips"][0]["trains"]["out"][0].pop("departure"), r"trips\[1\].trains.out"),
    (lambda p: p["trips"][0]["checks"]["out"].update(renfe="ok"), r"trips\[1\].checks.out"),
])
def test_a_damaged_plan_names_the_wrong_field(saved, change, field):
    saved("cards", change)
    with pytest.raises(UsageError, match=f"está dañado: falta '{field}'"):
        store.load_plan("viejo")


def test_a_file_that_is_not_a_plan(home):
    (home / "plans").mkdir()
    (home / "plans" / "viejo.json").write_text("[]")
    with pytest.raises(UsageError, match="no es un plan de trenes"):
        store.load_plan("viejo")
