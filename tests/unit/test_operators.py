from datetime import date
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from trenes.core import discounts
from trenes.core.errors import ApiChangedError, BlockedError
from trenes.core.models import Fare, Train
from trenes.core.schedule import Window
from trenes.core.stations import resolve
from trenes.operators import ouigo, renfe, renfe_legacy

MADRID, BARCELONA = resolve("Madrid"), resolve("Barcelona")
DAY = date(2027, 2, 5)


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


def test_ouigo_link(train):
    a, b = train("ouigo", DAY, "16:00", "19:00", 100), train("ouigo", date(2027, 2, 7), "20:00", "23:00", 100)
    query = parse_qs(urlsplit(ouigo.link(MADRID, BARCELONA, DAY, date(2027, 2, 7),
                                         [{"name": "Ana", "surname": "García"}, {}], a, b)).query)
    assert query["passengers[0][last_name]"] == ["García"]
    assert "passengers[1][first_name]" not in query
    assert query["outboundServiceId"] == [a.service_id]
    assert query["inboundProductFamilyId"] == ["BASIC"]


def test_renfe_transfer_leg_does_not_hide_the_route(fixture):
    doc = fixture("renfe_timetable")
    transfer = {"origin_stop_code": "17000", "destination_stop_code": "60000"}
    doc["travel_options"].append({"travel_path": [transfer]})
    doc["travel_options"].append(doc["travel_options"][0])
    assert len(renfe.parse_timetable(doc)) == 3


def test_renfe_link_has_the_dates():
    url, steps = renfe.link(MADRID, BARCELONA, DAY, date(2027, 2, 7))
    assert "departure-date=2027-02-05&return-date=2027-02-07" in url and steps == []
    url, steps = renfe.link(MADRID, BARCELONA, DAY)
    assert "return-date=2027-02-05" in url and "Solo ida" in steps[0]
    assert "return-date" not in renfe.link(MADRID, BARCELONA, date(2027, 1, 15))[0]


def test_renfe_round_trip_answer_is_read_by_direction(fixture):
    doc = fixture("renfe_fares_round_trip")
    assert doc["data"]["offer"]["travels"][0]["direction"] == "inbound"
    (outbound,) = renfe.parse_fares(doc).values()
    (inbound,) = renfe.parse_fares(doc, "inbound").values()
    assert [f.total_cents for f in outbound["fares"]] == [3735, 4108]
    assert [f.total_cents for f in inbound["fares"]] == [4980, 5478]
    assert "03082@2027-02-07T07:00" in renfe.parse_fares(doc, "inbound")
    with pytest.raises(ApiChangedError):
        renfe.parse_fares({"data": {"offer": {"travels": []}}})


@pytest.mark.parametrize("card, live", [("dorada", 2801), ("familia-general", 2988), ("familia-especial", 1868)])
def test_renfe_discount_estimate_matches_the_store(card, live):
    train = Train("renfe", "03063", "AVE", "2027-02-05T06:27:00+01:00", "2027-02-05T09:00:00+01:00", "Madrid",
                  "Barcelona", 0, True, [Fare("Básico", 3735)])
    discounts.estimate(train, [card])
    assert train.cheapest.total_cents == live


def test_renfe_store_follows_the_day(monkeypatch):
    calls = []
    monkeypatch.setattr(renfe, "SEARCH_SPACING", 0)
    monkeypatch.setattr(renfe_legacy, "search", lambda *args: calls.append(("legacy", args[2])) or [])
    monkeypatch.setattr(renfe, "_new_shop", lambda client, o, d, day, a, w, c: calls.append(("new", day)) or ([], 0))
    last, first = date(2027, 1, 24), date(2027, 1, 25)
    for day in (last, first):
        renfe.search(None, MADRID, BARCELONA, day, 1)
    assert calls == [("legacy", last), ("new", first)]
    assert renfe.same_shop(last, last) and renfe.same_shop(first, date(2027, 3, 1))
    assert not renfe.same_shop(last, first)
    assert "return-date" in renfe.link(MADRID, BARCELONA, last, first)[0]
