from datetime import date

from trenes.core import discounts, people
from trenes.core.models import Fare, Train
from trenes.core.stations import resolve
from trenes.operators import ouigo, renfe

MADRID, BARCELONA = resolve("Madrid"), resolve("Barcelona")
DAY = date(2027, 2, 5)


def test_age_group_follows_the_travel_date():
    person = {"birth": "2023-03-01"}
    assert people.group(person, date(2027, 2, 28)) == "baby"
    assert people.group(person, date(2027, 3, 1)) == "child"
    assert people.group({"birth": "2013-03-01"}, date(2027, 2, 28)) == "child"
    assert people.group({"birth": "2013-03-01"}, date(2027, 3, 1)) == "adult"
    assert people.group({}, DAY) == "adult"


def test_a_child_or_baby_needs_no_document_or_contact(monkeypatch):
    monkeypatch.setattr("trenes.core.schedule.today", lambda: date(2027, 1, 20))
    assert [f.key for f in people.missing({"birth": "2024-01-01"})] == []
    assert "document" in [f.key for f in people.missing({"birth": "1990-01-01"})]
    assert "document" in [f.key for f in people.missing({})]


def test_renfe_sends_children_with_type_p():
    body = renfe.fares_request(MADRID, BARCELONA, DAY, [], 2, 1)
    assert [(p["id"], p["type"]) for p in body["passengers"]] == [
        ("passenger_1", "A"), ("passenger_2", "A"), ("passenger_3", "P")]
    assert renfe.fares_request(MADRID, BARCELONA, DAY, [], 1)["passengers"][0]["type"] == "A"


def test_ouigo_sends_children_and_babies():
    body = ouigo.search_request(MADRID, BARCELONA, DAY, None, [None], 2, 1)
    assert [p["type"] for p in body["passengers"]] == ["A", "C", "C", "B"]
    assert [p["type"] for p in ouigo.search_request(MADRID, BARCELONA, DAY, None, [None])["passengers"]] == ["A"]
    query = ouigo.link(MADRID, BARCELONA, DAY, None, [{}], None, None, 1, 1)
    assert "passengers%5B1%5D%5Btype%5D=C" in query and "passengers%5B2%5D%5Btype%5D=B" in query


def test_estimate_leaves_the_child_fare_alone():
    train = Train("renfe", "1", "AVE", "2027-02-05T18:00:00+01:00", "2027-02-05T21:00:00+01:00", "A", "B", 0, True,
                  [Fare("Básico", 6000)])
    discounts.estimate(train, ["familia-general"], False, 1)
    assert train.cheapest.total_cents == 5400 and train.estimated


def test_purchase_does_not_guide_children_and_lists_them():
    from trenes import purchase

    plan = {"people": ["ana"], "adults": 1, "children": 2, "babies": 1}
    assert not purchase.can_guide(plan, {}, {"operator": "ouigo"})
    assert purchase.kids_step(plan) == ["Añade 2 niños y 1 bebé."]
    assert purchase.kids_step({"people": ["ana"], "adults": 1}) == []
