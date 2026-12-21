import json

import pytest

from trenes.core.errors import UsageError
from trenes.core.plans import kids_of
from trenes.planning import planner
from trenes.storage import store

from .helpers import call, make_plan

FIXTURES = ("first", "cards", "watch")


@pytest.fixture
def seen(monkeypatch, market):
    requests = []
    inner = planner.search

    def spy(asked, *args, **kwargs):
        requests.extend(asked)
        return inner(asked, *args, **kwargs)

    monkeypatch.setattr(planner, "search", spy)
    return requests


def family():
    store.save_people({
        "ana": {"name": "Ana", "surname": "Dos", "birth": "1990-05-05"},
        "leo": {"name": "Leo", "surname": "Dos", "birth": "2020-06-01"},
        "bea": {"name": "Bea", "surname": "Dos", "birth": "2026-08-01"},
    })


def test_search_counts_children_and_babies(seen):
    result = call("buscar", "Madrid", "Barcelona", "-d", "2027-02-05", "--adultos", "2", "--ninos", "1", "--bebes", "1",
                  "--json")
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert (data["adults"], data["children"], data["babies"]) == (2, 1, 1)
    assert [(r.adults, r.children, r.babies) for r in seen] == [(2, 1, 1)]


def test_english_aliases(seen):
    call("search", "Madrid", "Barcelona", "-d", "2027-02-05", "--children", "2", "--babies", "1", "--json")
    assert [(r.adults, r.children, r.babies) for r in seen] == [(1, 2, 1)]


def test_people_use_their_age_on_the_travel_date(seen):
    family()
    result = call("buscar", "Madrid", "Barcelona", "-d", "2027-02-05", "--para", "ana,leo,bea", "--json")
    assert result.exit_code == 0, result.output
    assert [(r.adults, r.children, r.babies) for r in seen] == [(1, 1, 1)]


def test_a_person_who_changes_group_stops_a_plan():
    family()
    store.save_people({**store.people(), "teo": {"name": "Teo", "surname": "Dos", "birth": "2013-06-15"}})
    with pytest.raises(UsageError, match="teo cambia de grupo de edad"):
        call("plan", "Madrid", "Barcelona", "--ida", "vie", "--mes", "2027-06", "--para", "ana,teo")


def test_plan_keeps_children_and_babies():
    family()
    make_plan("--para", "ana,leo,bea")
    plan = store.load_plan("feb")
    assert (plan["adults"], kids_of(plan), plan["kid_people"], plan["people"]) == (1, (1, 1), ["leo", "bea"], ["ana"])
    assert "1 niño y 1 bebé" in call("ver", "feb").output


def test_people_and_counts_exclude_each_other():
    family()
    with pytest.raises(UsageError, match="--para"):
        call("buscar", "Madrid", "Barcelona", "-d", "2027-02-05", "--para", "ana,leo", "--ninos", "1")


def test_a_party_needs_an_adult():
    family()
    with pytest.raises(UsageError, match="al menos un adulto"):
        call("buscar", "Madrid", "Barcelona", "-d", "2027-02-05", "--para", "leo")


def test_add_person_with_birth_date_and_no_document():
    result = call("personas", "añadir", "leo", "--nombre", "Leo", "--apellidos", "Dos", "--nacimiento", "01/06/2024",
                  "--descuento", "ninguno")
    assert result.exit_code == 0, result.output
    assert store.people()["leo"]["birth"] == "2024-06-01"
    assert "Falta" not in call("personas", "lista").output


@pytest.mark.parametrize("name", FIXTURES)
def test_old_plans_have_no_children(fixture, home, name):
    plan = fixture(f"plans/{name}")
    path = home / "plans" / "viejo.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(plan))
    loaded = store.load_plan("viejo")
    assert kids_of(loaded) == (0, 0)
    request = planner.request_for(loaded, {"out": loaded["trips"][0]["out"], "back": loaded["trips"][0]["back"]})
    assert (request.children, request.babies) == (0, 0)
    assert call("ver", "viejo").exit_code == 0
