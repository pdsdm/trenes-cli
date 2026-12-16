from datetime import date
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from trenes.errors import ApiChangedError, BlockedError, UsageError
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
    with pytest.raises(UsageError, match="Did you mean"):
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
