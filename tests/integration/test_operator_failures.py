import json
from datetime import date

import httpx
import pytest

from trenes.core.errors import ApiChangedError
from trenes.core.models import SearchResult
from trenes.core.schedule import Window
from trenes.core.stations import resolve
from trenes.operators import MODULES, iryo, ouigo, renfe
from trenes.planning import planner

from .test_operator_search import ouigo_web

MADRID, BARCELONA = resolve("Madrid"), resolve("Barcelona")
DAY = date(2027, 2, 5)
CAPTCHA = "<html><body><div class='g-recaptcha'>Verifica que eres humano</div></body></html>"


def test_every_operator_has_the_common_interface():
    assert list(MODULES) == ["renfe", "ouigo", "iryo"]
    for key, module in MODULES.items():
        assert module.name == key
        assert isinstance(module.needs_browser, bool)
        assert callable(module.search) and callable(module.link)


@pytest.mark.parametrize("response", [
    httpx.Response(403, json={}),
    httpx.Response(429, json={}),
    httpx.Response(200, html=CAPTCHA),
])
def test_renfe_blocked_answers(monkeypatch, response):
    monkeypatch.setattr(renfe, "SEARCH_SPACING", 0)
    client = renfe.Client(httpx.MockTransport(lambda request: response))
    result = renfe.search(client, MADRID, BARCELONA, DAY, 1, Window())
    assert result.status == "blocked" and result.trains == []


@pytest.mark.parametrize("response, status", [
    (httpx.Response(429), "blocked"),
    (httpx.Response(200, html=CAPTCHA), "blocked"),
    (httpx.Response(200, json={"unexpected": True}), "no_trains"),
])
def test_ouigo_blocked_answers(fixture, monkeypatch, response, status):
    monkeypatch.setattr(ouigo, "SPACING", 0)
    monkeypatch.setattr(ouigo.time, "sleep", lambda _: None)
    monkeypatch.setattr(ouigo.Browser, "fetch", lambda self, url: {"outbound": []})
    with ouigo_web(fixture, [], **{ouigo.API: response}) as client:
        result = ouigo.search(client, MADRID, BARCELONA, DAY, None, [None])[0]
    assert result.status == status


def test_changed_format_is_reported(fixture):
    document = fixture("ouigo")
    for journey in document["outbound"]:
        del journey["segments"]
    with pytest.raises(ApiChangedError):
        ouigo.parse(document, "outbound")
    timetable = fixture("renfe_timetable")
    for option in timetable["travel_options"]:
        option.pop("travel_path", None)
    with pytest.raises(ApiChangedError):
        renfe.parse_timetable(timetable)
    with pytest.raises(ApiChangedError):
        renfe.parse_fares({"journeys": [{}]})
    with pytest.raises(ApiChangedError):
        iryo.parse({"journeys": [{}]}, MADRID, BARCELONA)


def test_renfe_changed_format_becomes_a_status(monkeypatch):
    monkeypatch.setattr(renfe, "SEARCH_SPACING", 0)
    answers = {
        "arch-config.json": {"arch": {"security": {"apiKey": "key"}}},
        "public": {"accessToken": "a.e30.c", "expiresIn": 1800},
        "search-travel": {"travel_options": [{}]},
    }
    client = renfe.Client(httpx.MockTransport(
        lambda request: httpx.Response(200, json=answers[request.url.path.rsplit("/", 1)[1]])))
    result = renfe.search(client, MADRID, BARCELONA, DAY, 1, Window())
    assert result.status == "api_changed"


def test_one_operator_fails_and_the_others_keep_their_trains(offline_clients, monkeypatch, train):
    def renfe_ok(client, a, b, day, adults, window, *kids):
        return SearchResult("renfe", day, "ok", [train("renfe", day, "18:00", "21:00", 5000)])

    def ouigo_blocked(client, a, b, day, back, cards, *kids):
        return [SearchResult("ouigo", day, "blocked", message="Ouigo ha rechazado la consulta (429).")]

    def iryo_crash(browser, a, b, day, adults):
        raise RuntimeError("boom")

    monkeypatch.setattr(planner.renfe, "search", renfe_ok)
    monkeypatch.setattr(planner.ouigo, "search", ouigo_blocked)
    monkeypatch.setattr(planner.iryo, "search", iryo_crash)
    request = planner.Request(MADRID, BARCELONA, DAY, None, Window(), Window(), [None])
    found = planner.search([request], ["renfe", "ouigo", "iryo"])[0]
    by_operator = {r.operator: r for r in found["out"]}
    assert [t.operator for t in by_operator["renfe"].trains] == ["renfe"]
    assert by_operator["ouigo"].status == "blocked"
    assert by_operator["iryo"].status == "upstream_unavailable"
    assert "RuntimeError" in by_operator["iryo"].message
    report = planner.coverage(found["out"])
    assert report["renfe"] == {"status": "ok", "failed": []}
    assert report["ouigo"]["status"] == "failed"
    assert report["ouigo"]["failed"][0]["status"] == "blocked"
    assert report["iryo"]["failed"][0]["message"].startswith("Iryo ha fallado")
    json.dumps(report)


def test_coverage_marks_partial_and_unasked_operators(train):
    results = [SearchResult("renfe", DAY, "ok"), SearchResult("renfe", date(2027, 2, 6), "blocked", message="x"),
               SearchResult("ouigo", DAY, "not_checked"), SearchResult("iryo", DAY, "not_served")]
    report = planner.coverage(results)
    assert report["renfe"]["status"] == "partial"
    assert report["ouigo"]["status"] == "not_checked"
    assert report["iryo"]["status"] == "ok"
