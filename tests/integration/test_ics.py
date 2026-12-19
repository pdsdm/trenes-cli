from datetime import date

import pytest

from trenes import ics
from trenes.core.errors import UsageError
from trenes.core.schedule import Rule
from trenes.core.stations import resolve
from trenes.planning import planner
from trenes.storage import store


@pytest.fixture
def plan(market):
    store.save_people({"pep": {"name": "Josep", "surname": "Uno"}})
    doc = planner.new_plan("feb", resolve("Madrid"), resolve("Barcelona"), Rule.parse("fri"), Rule.parse("sun"),
                           [(date(2027, 2, 5), date(2027, 2, 7)), (date(2027, 7, 2), date(2027, 7, 4))],
                           ["pep"], [None], None, "price", ["renfe", "ouigo"])
    planner.refresh(doc, doc["trips"])
    doc["trips"][0]["bookings"][0].update(state="paid", locator="ABC,1")
    return doc


def fields(text):
    lines = text.replace("\r\n ", "").split("\r\n")
    events, item = [], None
    for line in lines:
        if line == "BEGIN:VEVENT":
            item = {}
        elif line == "END:VEVENT":
            events.append(item)
            item = None
        elif item is not None:
            name, _, value = line.partition(":")
            item[name] = value
    return events


def test_only_paid_trains_in_utc(plan):
    events = fields(ics.calendar(plan))
    assert [e["DTSTART"] for e in events] == ["20270205T180000Z", "20270207T180000Z"]
    assert events[0]["DTEND"] == "20270205T210000Z"
    assert events[0]["LOCATION"] == "A"
    assert "Localizador: ABC\\,1" in events[0]["DESCRIPTION"] and "Ouigo 1900" in events[0]["DESCRIPTION"]
    assert not any("No comprado" in e["SUMMARY"] for e in events)


def test_other_states_are_marked_and_summer_time_is_right(plan):
    events = fields(ics.calendar(plan, only_paid=False))
    assert len(events) == 4
    assert events[2]["DTSTART"] == "20270702T170000Z"
    assert events[2]["SUMMARY"].startswith("No comprado: ") and events[2]["STATUS"] == "TENTATIVE"
    plan["trips"][1]["skip"] = True
    assert len(fields(ics.calendar(plan, only_paid=False))) == 2


def test_uid_survives_a_change_of_train(plan):
    before = [e["UID"] for e in fields(ics.calendar(plan, only_paid=False))]
    planner.pin(plan, plan["trips"][1], "out", "renfe:18:00")
    planner.choose(plan, plan["trips"][1])
    after = fields(ics.calendar(plan, only_paid=False))
    assert [e["UID"] for e in after] == before and len(set(before)) == 4
    assert after[2]["DTSTART"] == "20270702T160000Z"


def test_lines_are_folded_without_breaking_characters(plan):
    name = "Estación, de; Ñuñoa\\" + "ñ€🚄" * 40
    plan["trips"][0]["trains"]["out"][1]["origin"] = name
    text = ics.calendar(plan)
    raw = text.encode()
    assert raw.endswith(b"END:VCALENDAR\r\n") and b"\n" not in raw.replace(b"\r\n", b"")
    assert all(len(line) <= 75 and line.decode() is not None for line in raw.split(b"\r\n"))
    assert fields(text)[0]["LOCATION"] == "Estación\\, de\\; Ñuñoa\\\\" + "ñ€🚄" * 40


def test_no_names_and_no_empty_calendar(plan):
    text = ics.calendar(plan).lower()
    assert "pep" not in text and "uno" not in text
    plan["trips"][0]["bookings"][0]["state"] = "opened"
    with pytest.raises(UsageError, match="pagados"):
        ics.calendar(plan)
