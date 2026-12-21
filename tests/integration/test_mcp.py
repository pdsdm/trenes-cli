import asyncio
import copy
import json
import sys
from datetime import date

import pytest

pytest.importorskip("mcp")

from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

import trenes  # noqa: E402
from trenes import mcp_server  # noqa: E402
from trenes.core.errors import UsageError  # noqa: E402
from trenes.core.models import SearchResult  # noqa: E402
from trenes.planning import planner  # noqa: E402
from trenes.storage import store  # noqa: E402

from .helpers import call, make_plan  # noqa: E402

READ = ["search_stations", "search_trains", "list_plans", "show_plan", "monthly_prices", "compare_options",
        "check_budget", "flexible_alternatives", "purchase_advice", "fares"]
WRITE = ["create_plan", "edit_plan", "set_alerts", "start_purchase"]


def tools():
    return {t.name: t for t in asyncio.run(mcp_server.server.list_tools())}


def test_tools_have_read_or_change_annotations():
    found = tools()
    assert sorted(found) == sorted(READ + WRITE)
    for name in READ:
        assert found[name].annotations.read_only_hint is True
    for name in WRITE:
        assert found[name].annotations.read_only_hint is False
        assert "confirm" in found[name].input_schema["properties"]
    assert found["create_plan"].annotations.destructive_hint is True
    assert found["edit_plan"].annotations.destructive_hint is True


def test_stations_returns_the_json_of_the_cli():
    hits = mcp_server.search_stations("Atocha")
    assert hits == json.loads(call("estaciones", "Atocha", "--json").output)
    assert hits


def test_search_trains_has_cents(market):
    found = mcp_server.search_trains("Madrid", "Barcelona", "2027-02-05")
    trains = [t for r in found["out"] for t in r["trains"]]
    assert trains and all(isinstance(t["fares"][0]["total_cents"], int) for t in trains)
    assert found["adults"] == 1


def test_read_tools_on_a_plan(market):
    assert mcp_server.list_plans() == []
    make_plan()
    assert mcp_server.list_plans() == ["feb"]
    assert mcp_server.show_plan("feb")["name"] == "feb"
    assert mcp_server.show_plan("feb", 1)["n"] == 1
    assert mcp_server.compare_options("feb")
    assert mcp_server.check_budget("feb", 10000)["fits"] is not None
    assert mcp_server.purchase_advice("feb")["plan"] == "feb"
    assert "trips" in mcp_server.flexible_alternatives("feb")
    assert "OUIGO" in mcp_server.trip_fares("feb", 1)["text"]


def test_monthly_prices(offline_clients, monkeypatch, train):
    def answer(operator, day):
        return SearchResult(operator, day, "ok", [train(operator, day, "18:00", "21:00", 5000 + day.day)])

    monkeypatch.setattr(planner.renfe, "search", lambda client, a, b, day, adults, window, *kids: answer("renfe", day))
    monkeypatch.setattr(planner.ouigo, "search", lambda browser, a, b, day, back, cards, *kids: [answer("ouigo", day)])
    monkeypatch.setattr(planner.iryo, "search", lambda browser, a, b, day, adults: answer("iryo", day))
    monkeypatch.setattr("trenes.core.schedule.today", lambda: date(2027, 1, 20))
    found = mcp_server.monthly_prices("Madrid", "Barcelona", "2027-02", "viernes")
    assert found["month"] == "2027-02" and found["out"]


def test_errors_become_tool_errors():
    with pytest.raises(ToolError) as caught:
        mcp_server.show_plan("nada")
    assert json.loads(str(caught.value)[str(caught.value).index("{"):])["error"]["type"] == "usage"


def test_create_plan_needs_confirm(market):
    shown = mcp_server.create_plan("Madrid", "Barcelona", "vie", "dom", month="febrero", name="feb")
    assert shown["preview"] is True and shown["applied"] is False and len(shown["trips"]) == 4
    assert store.plan_names() == []
    made = mcp_server.create_plan("Madrid", "Barcelona", "vie", "dom", month="febrero", name="feb", confirm=True)
    assert made["applied"] is True and made["plan"]["name"] == "feb"
    assert store.plan_names() == ["feb"]


def test_edit_plan_needs_confirm(market):
    make_plan()
    before = copy.deepcopy(store.load_plan("feb"))
    shown = mcp_server.edit_plan("feb", 2, skip=True)
    assert shown["preview"] is True and shown["current"]["skip"] is False
    assert store.load_plan("feb") == before
    done = mcp_server.edit_plan("feb", 2, skip=True, confirm=True)
    assert done["applied"] is True
    assert store.load_plan("feb")["trips"][1]["skip"] is True


def test_alerts_need_confirm(market, monkeypatch):
    make_plan()
    before = copy.deepcopy(store.load_plan("feb"))
    shown = mcp_server.set_alerts("feb", target_euros=100)
    assert shown["preview"] is True and shown["options"]["target_cents"] == 10000
    assert store.load_plan("feb") == before
    with pytest.raises(ToolError):
        mcp_server.set_alerts("feb", every_hours=1)


def test_purchase_only_returns_the_command(market, monkeypatch):
    make_plan()
    opened = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url))
    shown = mcp_server.start_purchase("feb")
    assert shown["preview"] is True and "command" not in shown and shown["pending"]
    done = mcp_server.start_purchase("feb", 2, confirm=True)
    assert done["command"] == "trenes comprar feb --viaje 2" and done["applied"] is False
    assert opened == []


def test_command_says_what_is_missing(monkeypatch):
    monkeypatch.delitem(sys.modules, "trenes.mcp_server")
    monkeypatch.delattr(trenes, "mcp_server")
    monkeypatch.setitem(sys.modules, "mcp.server.mcpserver", None)
    with pytest.raises(UsageError, match="uv sync --extra mcp"):
        call("mcp")


def test_search_trains_counts_children_and_babies(market):
    found = mcp_server.search_trains("Madrid", "Barcelona", "2027-02-05", adults=2, children=1, babies=1)
    assert found["adults"] == 2 and found["children"] == 1 and found["babies"] == 1


def test_monthly_prices_counts_children_and_babies(offline_clients, monkeypatch, train):
    def answer(operator, day):
        return SearchResult(operator, day, "ok", [train(operator, day, "18:00", "21:00", 5000 + day.day)])

    monkeypatch.setattr(planner.renfe, "search", lambda client, a, b, day, adults, window, *kids: answer("renfe", day))
    monkeypatch.setattr(planner.ouigo, "search", lambda browser, a, b, day, back, cards, *kids: [answer("ouigo", day)])
    monkeypatch.setattr(planner.iryo, "search", lambda browser, a, b, day, adults: answer("iryo", day))
    monkeypatch.setattr("trenes.core.schedule.today", lambda: date(2027, 1, 20))
    found = mcp_server.monthly_prices("Madrid", "Barcelona", "2027-02", "viernes", children=2, babies=1)
    assert found["children"] == 2 and found["babies"] == 1


def test_create_plan_keeps_children_and_babies(market):
    shown = mcp_server.create_plan("Madrid", "Barcelona", "vie", "dom", month="febrero", name="kids", children=1,
                                   babies=1)
    assert shown["arguments"]["children"] == 1 and shown["arguments"]["babies"] == 1
    made = mcp_server.create_plan("Madrid", "Barcelona", "vie", "dom", month="febrero", name="kids", children=1,
                                  babies=1, confirm=True)
    assert made["plan"]["children"] == 1 and made["plan"]["babies"] == 1

