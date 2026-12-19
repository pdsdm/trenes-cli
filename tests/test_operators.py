import json
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from trenes import discounts
from trenes.errors import ApiChangedError, BlockedError, UsageError
from trenes.models import useful
from trenes.operators import iryo, ouigo, renfe, renfe_legacy
from trenes.schedule import Window
from trenes.stations import ouigo_serves, resolve

MADRID, BARCELONA = resolve("Madrid"), resolve("Barcelona")
DAY = date(2027, 2, 5)


def test_station_codes():
    assert [MADRID.code_for(o) for o in ("renfe", "ouigo", "iryo")] == ["MADRI", "MT1", "X0000"]
    assert [resolve("Valencia").code_for(o) for o in ("renfe", "ouigo", "iryo")] == ["VALEN", "7103216", "03216"]
    assert resolve("Vigo").code_for("ouigo") is None
    assert ouigo_serves(MADRID, BARCELONA) and not ouigo_serves(MADRID, resolve("Vigo"))
    with pytest.raises(UsageError, match="Quieres decir"):
        resolve("Barzelona Sants")


def test_renfe_join(fixture):
    rows = renfe.parse_timetable(fixture("renfe_timetable"))
    fares = renfe.parse_fares(fixture("renfe_fares"))
    assert len(rows) == 3
    assert fares[rows[0]["key"]]["fares"][0].total_cents == 7470
    assert f"{rows[0]['local']:%H:%M}" == "06:27"


def test_renfe_passengers(fixture):
    rows = renfe.parse_timetable(fixture("renfe_timetable"))
    body = renfe.fares_request(MADRID, BARCELONA, DAY, rows, 3)
    assert [p["id"] for p in body["passengers"]] == ["passenger_1", "passenger_2", "passenger_3"]


def test_renfe_block_and_change():
    def client(status, **kw):
        return renfe.Client(httpx.MockTransport(lambda request: httpx.Response(status, **kw)))
    with pytest.raises(BlockedError):
        client(403, json={}).request("GET", "https://example.test", {})
    with pytest.raises(BlockedError):
        client(200, html="<p>wait</p>").request("GET", "https://example.test", {})
    with pytest.raises(ApiChangedError):
        renfe.parse_timetable({"travel_options": [{}]})
    result = renfe.search(client(403, json={}), MADRID, BARCELONA, DAY, 1, Window())
    assert result.status == "blocked"


def test_legacy_price_is_for_all_travellers():
    doc = renfe_legacy.read_literal(
        '{listadoTrenes:[{hayError:false,listviajeViewEnlaceBean:[{razonNoDisponible:"8",completo:false,'
        'tarifasDisponibles:[{titulo:"B\\u00E1sico",precioTarifa:"31,5"}],trayectos:[{fecha:"2027-01-15",'
        'horaSalida:"22:30",horaLlegada:"01:10",cdgoTren:"03063",tipoTren:"AVE",cdgoEstacionOrigenTrayecto:"60000",'
        'cdgoEstacionDestinoTrayecto:"71801"}]}]}]});')
    (train,) = renfe_legacy.parse(doc, 2)
    assert train.cheapest.total_cents == 6300
    assert train.minutes == 160


def test_ouigo_parse(fixture):
    trains = ouigo.parse(fixture("ouigo"), "outbound")
    assert trains[0].cheapest.total_cents == 1700
    assert trains[0].cheapest.family == "OUIGO_ESSENTIAL"
    with pytest.raises(ApiChangedError):
        ouigo.parse({"outbound": [{}]}, "outbound")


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
    monkeypatch.setattr(ouigo.Browser, "fetch", lambda self, url: opened.append(url) or {})
    monkeypatch.setattr(ouigo, "parse", lambda doc, direction: [train("ouigo", DAY, "19:00", "22:00", 100)])
    with ouigo_web(fixture, [], **{path: response}) as client:
        result = ouigo.search(client, MADRID, BARCELONA, DAY, None, [None])[0]
    assert (result.status, bool(opened)) == (status, chrome)


def test_iryo_parse(fixture):
    trains = iryo.parse(fixture("iryo"), MADRID, BARCELONA)
    assert [(t.departure, t.arrival, t.available) for t in trains] == [
        ("2027-01-15T06:09:00+01:00", "2027-01-15T09:25:00+01:00", True),
        ("2027-01-15T07:12:00+01:00", "2027-01-15T10:20:00+01:00", False)]
    assert [(f.name, f.total_cents) for f in trains[0].fares] == [
        ("Inicial", 3110), ("Inicial Superior", 3710), ("Infinita", 5401), ("Infinita Bistró", 7462)]
    assert trains[0].service == "0609" and trains[1].cheapest is None
    with pytest.raises(ApiChangedError):
        iryo.parse({"data": {}}, MADRID, BARCELONA)


def test_ouigo_link(train):
    a, b = train("ouigo", DAY, "16:00", "19:00", 100), train("ouigo", date(2027, 2, 7), "20:00", "23:00", 100)
    query = parse_qs(urlsplit(ouigo.link(MADRID, BARCELONA, DAY, date(2027, 2, 7),
                                         [{"name": "Ana", "surname": "García"}, {}], a, b)).query)
    assert query["passengers[0][last_name]"] == ["García"]
    assert "passengers[1][first_name]" not in query
    assert query["outboundServiceId"] == [a.service_id]
    assert query["inboundProductFamilyId"] == ["BASIC"]


def test_iryo_text():
    text = """Buscar 10:15
    07:00 Madrid 2h 45min 09:45 Barcelona Inicial 41,50 € Singular 62 € desde 1 €
    16:30 02:40 h 19:10 99,00€
    22:00 10:00 20 €
    21:00 23:50 Completo"""
    trains = iryo.parse_text(text, MADRID, BARCELONA, DAY, 2)
    assert [(f"{t.leaves:%H:%M}", f"{t.arrives:%H:%M}", t.cheapest.total_cents) for t in trains] == [
        ("07:00", "09:45", 8300), ("16:30", "19:10", 19800)]
    assert iryo.parse_text("no trains here", MADRID, BARCELONA, DAY, 1) == []


def test_renfe_transfer_leg_does_not_hide_the_route(fixture):
    doc = fixture("renfe_timetable")
    transfer = {"origin_stop_code": "17000", "destination_stop_code": "60000"}
    doc["travel_options"].append({"travel_path": [transfer]})
    doc["travel_options"].append(doc["travel_options"][0])
    assert len(renfe.parse_timetable(doc)) == 3


def test_worse_connections_are_hidden(train):
    direct = train("ouigo", DAY, "10:00", "13:00", 3000)
    slow, early, full = (train("renfe", DAY, a, b, c) for a, b, c in (
        ("09:00", "14:00", 4000), ("06:00", "09:00", 4000), ("11:00", "12:30", 2000)))
    slow.changes = early.changes = full.changes = 1
    full.available = False
    assert useful([direct, slow, early, full]) == [direct, early]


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


def test_renfe_link_has_the_dates():
    url, steps = renfe.link(MADRID, BARCELONA, DAY, date(2027, 2, 7))
    assert "departure-date=2027-02-05&return-date=2027-02-07" in url and steps == []
    url, steps = renfe.link(MADRID, BARCELONA, DAY)
    assert "return-date=2027-02-05" in url and "Solo ida" in steps[0]
    assert "return-date" not in renfe.link(MADRID, BARCELONA, date(2027, 1, 15))[0]


@pytest.mark.parametrize("cards, kind, day, cents", [
    (["familia-general", None], "AVE", DAY, 9000), (["familia-especial"] * 2, "AVE", DAY, 5000),
    (["dorada", None], "AVLO", DAY, 10000), (["dorada", None], "AVANT", date(2027, 2, 6), 8000),
    (["estudiante", None], "AVE", DAY, 10000),
])
def test_discounts(train, cards, kind, day, cents):
    item = train("renfe", day, "10:00", "13:00", 10000)
    item.kind = kind
    discounts.estimate(item, cards)
    assert item.cheapest.total_cents == cents and item.estimated == (cents != 10000)


def test_family_card_is_not_valid_abroad(train):
    item = train("renfe", DAY, "10:00", "13:00", 10000)
    discounts.estimate(item, ["familia-general"], discounts.is_abroad(BARCELONA, resolve("Marseille")))
    assert item.cheapest.total_cents == 10000


def test_iryo_real_page():
    text = (Path(__file__).parent / "fixtures" / "iryo.txt").read_text()
    trains = iryo.parse_text(text, MADRID, BARCELONA, DAY, 1)
    assert len(trains) == 15
    assert [(f"{t.leaves:%H:%M}", f"{t.arrives:%H:%M}", t.cheapest.total_cents) for t in (trains[0], trains[-1])] == [
        ("06:09", "09:25", 3642), ("20:22", "23:39", 3644)]
    assert iryo.page_dates(text) == {(5, 2)}
    assert iryo.page_problem(text, MADRID, BARCELONA, DAY) is None
    assert "Necesito el dom 7 feb" in iryo.page_problem(text, MADRID, BARCELONA, date(2027, 2, 7))
    assert "contrario" in iryo.page_problem(text, BARCELONA, MADRID, DAY)
    assert "2 adultos" in iryo.page_problem(text.replace("1 Adulto", "2 Adultos"), MADRID, BARCELONA, DAY)
