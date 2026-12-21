import json
from datetime import date, datetime
from pathlib import Path

import pytest

from trenes.core.models import Fare, SearchResult, Train
from trenes.core.schedule import MADRID


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("TRENES_HOME", str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def no_chrome(monkeypatch):
    from trenes import browser, checkout
    from trenes.core.errors import UpstreamError

    async def refuse(self):
        raise UpstreamError("Los tests no abren Chrome.")

    monkeypatch.setattr(browser.Browser, "_start", refuse)
    monkeypatch.setattr(browser.Session, "_start", refuse)
    monkeypatch.setattr(checkout.Window, "_open", lambda self, url: refuse(self))


@pytest.fixture
def fixture():
    return lambda name: json.loads((Path(__file__).parent / "fixtures" / f"{name}.json").read_text())


@pytest.fixture
def train():
    def make(operator, day, leaves, arrives, cents, available=True):
        def at(text):
            hour, minute = map(int, text.split(":"))
            return datetime(day.year, day.month, day.day, hour, minute, tzinfo=MADRID).isoformat()
        return Train(operator, leaves.replace(":", ""), operator, at(leaves), at(arrives), "A", "B", 0, available,
                     [Fare("basic", cents, "BASIC")], f"id-{operator}-{day}-{leaves}")
    return make


@pytest.fixture
def market(monkeypatch, train):
    from trenes.planning import planner

    state = {"out": 5000, "back": 4000, "renfe": "ok"}

    def fake(requests, operators, progress=None, fresh=True, stats=None, live=False):
        found = []
        for r in requests:
            days = {"out": r.day, "back": r.back}
            found.append({d: [x for x in (
                SearchResult("renfe", days[d], state["renfe"],
                             [train("renfe", days[d], "18:00", "21:00", 6000)] if state["renfe"] == "ok" else [],
                             None if state["renfe"] == "ok" else "refused"),
                SearchResult("ouigo", days[d], "ok", [train("ouigo", days[d], "19:00", "22:00", state["back" if r.origin.code == "BARCE" else d])]),
                SearchResult("iryo", days[d], "ok", [train("iryo", days[d], "06:09", "09:25", 3645)])
                if state.get("iryo") else SearchResult("iryo", days[d], "not_checked"))
                if x.operator in operators] if days[d] else []
                for d in ("out", "back")})
        return found

    monkeypatch.setattr(planner, "search", fake)
    monkeypatch.setattr("trenes.core.schedule.today", lambda: date(2027, 1, 20))
    return state
