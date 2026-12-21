import json
from datetime import date

import httpx
import pytest

from trenes.core.errors import UpstreamError
from trenes.core.schedule import Window
from trenes.core.stations import resolve
from trenes.operators import ouigo, renfe

MADRID, BARCELONA = resolve("Madrid"), resolve("Barcelona")
DAY = date(2027, 2, 5)


def ouigo_web(fixture, asked, **changes):
    page = '<script src="/assets/index-1a.js"></script>'
    script = ('VITE__SALES_API_URL:"https://api.ouigo.com",VITE__API_USERNAME:"web",'
              'VITE__API_PASSWORD:"public"')
    answers = {"/es-ES/": httpx.Response(200, html=page), "/assets/index-1a.js": httpx.Response(200, text=script),
               ouigo.LOGIN: httpx.Response(200, json={"token": "abc"}),
               ouigo.API: httpx.Response(200, json=fixture("ouigo")), **changes}

    def answer(request):
        asked.append(request)
        return answers[request.url.path]

    return ouigo.Client(httpx.MockTransport(answer))


def test_ouigo_search_without_chrome(fixture, monkeypatch):
    monkeypatch.setattr(ouigo, "SPACING", 0)
    asked = []
    with ouigo_web(fixture, asked) as client:
        for _ in range(2):
            doc = client.search(MADRID, BARCELONA, DAY, None, ["familia-general", "dorada", None])
    assert doc == fixture("ouigo")
    assert [r.url.path for r in asked] == ["/es-ES/", "/assets/index-1a.js", ouigo.LOGIN, ouigo.API, ouigo.API]
    assert json.loads(asked[2].content) == {"username": "web", "password": "public"}
    assert asked[3].headers["authorization"] == "Bearer abc"
    body = json.loads(asked[3].content)
    assert [[c["code"] for c in p["discount_cards"]] for p in body["passengers"]] == [["FAM3"], [], []]
    assert body["outbound_date"] == DAY.isoformat() and "inbound_date" not in body


@pytest.mark.parametrize("path, response, status, chrome", [
    (ouigo.API, httpx.Response(403), "blocked", False),
    (ouigo.API, httpx.Response(401), "blocked", False),
    (ouigo.API, httpx.Response(302, headers={"location": "/wait"}), "blocked", False),
    (ouigo.API, httpx.Response(200, html="<p>wait</p>"), "blocked", False),
    ("/es-ES/", httpx.Response(302, headers={"location": "/wait"}), "blocked", False),
    (ouigo.API, httpx.Response(500), "upstream_unavailable", False),
    (ouigo.LOGIN, httpx.Response(401), "ok", True),
    (ouigo.API, httpx.Response(200, json={}), "ok", True),
    ("/assets/index-1a.js", httpx.Response(200, text="VITE__API_USERNAME"), "ok", True),
])
def test_ouigo_uses_chrome_only_when_the_format_changes(fixture, monkeypatch, train, path, response, status, chrome):
    opened = []
    monkeypatch.setattr(ouigo.time, "sleep", lambda _: None)
    monkeypatch.setattr(ouigo.Browser, "fetch", lambda self, url: opened.append(url) or {})
    monkeypatch.setattr(ouigo, "parse", lambda doc, direction: [train("ouigo", DAY, "19:00", "22:00", 100)])
    with ouigo_web(fixture, [], **{path: response}) as client:
        result = ouigo.search(client, MADRID, BARCELONA, DAY, None, [None])[0]
    assert (result.status, bool(opened)) == (status, chrome)


@pytest.mark.parametrize("failures, status, asked", [
    ([httpx.RemoteProtocolError("closed")], "ok", 2),
    ([httpx.Response(500), httpx.ConnectError("down")], "ok", 3),
    ([httpx.RemoteProtocolError("closed")] * 3, "upstream_unavailable", 3),
    ([httpx.Response(500)] * 3, "upstream_unavailable", 3),
    ([httpx.ReadTimeout("slow")] * 3, "upstream_unavailable", 3),
    ([httpx.ReadTimeout("slow")], "ok", 2),
    ([httpx.Response(403)], "blocked", 1),
    ([httpx.Response(503)], "blocked", 1),
])
def test_ouigo_retries_only_temporary_errors(fixture, monkeypatch, train, failures, status, asked):
    pending, searches = list(failures), []
    monkeypatch.setattr(ouigo.time, "sleep", lambda _: None)
    monkeypatch.setattr(ouigo, "parse", lambda doc, direction: [train("ouigo", DAY, "19:00", "22:00", 100)])
    with ouigo_web(fixture, []) as client:
        send = client._http.request

        def request(method, url, **kw):
            if not url.endswith(ouigo.API):
                return send(method, url, **kw)
            searches.append(url)
            if not pending:
                return send(method, url, **kw)
            failure = pending.pop(0)
            if isinstance(failure, Exception):
                raise failure
            return failure

        monkeypatch.setattr(client._http, "request", request)
        result = ouigo.search(client, MADRID, BARCELONA, DAY, None, [None])[0]
    assert (result.status, len(searches)) == (status, asked)


def test_renfe_full_search(fixture, monkeypatch):
    monkeypatch.setattr(renfe, "SEARCH_SPACING", 0)
    timetable = fixture("renfe_timetable")
    timetable["travel_options"].append({"travel_path": [{"origin_stop_code": "17000"}]})
    answers = {
        "arch-config.json": {"arch": {"security": {"apiKey": "key"}}},
        "public": {"accessToken": "a.e30.c", "expiresIn": 1800},
        "search-travel": timetable,
        "journey-search": fixture("renfe_fares"),
    }
    client = renfe.Client(httpx.MockTransport(
        lambda request: httpx.Response(200, json=answers[request.url.path.rsplit("/", 1)[1]])))
    monkeypatch.setattr(renfe, "FIRST_NEW_SHOP_DAY", date(2000, 1, 1))

    class Clock(renfe.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2027, 1, 20, tzinfo=tz)

    monkeypatch.setattr(renfe, "datetime", Clock)
    result = renfe.search(client, MADRID, BARCELONA, DAY, 2, Window.parse("06:00-07:00"))
    assert result.status == "ok" and "1 conexión con cambio" in result.message
    assert [(t.service, t.cheapest.total_cents) for t in result.trains][0] == ("03063", 7470)
    assert all(t.leaves.hour == 6 for t in result.trains)


def test_browser_failure_is_an_upstream_error(monkeypatch):
    class Broken:
        async def get(self, *args, **kwargs):
            raise ConnectionError("Target closed")

    async def broken():
        return Broken()

    with ouigo.browser() as browser:
        monkeypatch.setattr(browser, "_start", broken)
        with pytest.raises(UpstreamError):
            browser.fetch("https://example.test")
