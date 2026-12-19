from datetime import date
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from trenes.core.errors import ApiChangedError, BlockedError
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
