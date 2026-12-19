import copy
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from trenes import cli, planner, purchase, store
from trenes.errors import UpstreamError, UsageError
from trenes.operators import iryo, ouigo
from trenes.stations import resolve

MADRID, BARCELONA = resolve("Madrid"), resolve("Barcelona")
DAY = date(2027, 2, 5)


def call(*args, **kw):
    return CliRunner().invoke(cli.app, list(args), catch_exceptions=False, **kw)


@pytest.fixture
def opened(market, monkeypatch):
    urls = []
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: urls.append(url) or True)
    monkeypatch.setattr(cli, "need_terminal", lambda command: None)
    return urls


def make(*args, name="feb", month="febrero", back="dom"):
    call("plan", "Madrid", "Barcelona", "--ida", "vie", "--vuelta", back, "--mes", month, "--nombre", name, *args)


def trip(name="feb", n=1):
    return store.load_plan(name)["trips"][n - 1]


def test_plan_name_ignores_case(opened):
    make()
    call("marcar", "feb", "--viaje", "1", "--estado", "pagado")
    with pytest.raises(UsageError, match="ya existe"):
        make(name="Feb")
    with pytest.raises(UsageError, match="pagadas"):
        make("--reemplazar", name="FEB")
    assert trip()["bookings"][0]["state"] == "paid"


def test_changed_card_needs_a_refresh(opened):
    call("personas", "añadir", "ana", "--nombre", "A", "--apellidos", "B", "--descuento", "especial")
    make("--para", "ana")
    call("personas", "añadir", "ana", "--nombre", "A", "--apellidos", "B", "--descuento", "ninguno")
    with pytest.raises(UsageError, match="Ha cambiado el descuento"):
        call("comprar", "feb", "--viaje", "1", "--si", "--sin-esperar")
    call("actualizar", "feb")
    assert store.load_plan("feb")["cards"] == [None]
    call("personas", "quitar", "ana")
    with pytest.raises(UsageError, match="ya no está"):
        call("comprar", "feb", "--viaje", "1", "--si", "--sin-esperar")
    assert opened == []


def iryo_plan(hours):
    make()
    doc = store.load_plan("feb")
    item = doc["trips"][0]
    for direction, (a, b) in {"out": (MADRID, BARCELONA), "back": (BARCELONA, MADRID)}.items():
        day = date.fromisoformat(item[direction])
        train = iryo.make_train(a, b, day, datetime(2027, 1, 1, 18).time(), datetime(2027, 1, 1, 21).time(), 1000, 1)
        train.fetched_at = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        planner.set_iryo(doc, item, direction, [train])
    planner.save(doc)


def test_old_iryo_price_stops_the_purchase(opened):
    iryo_plan(hours=72)
    assert "Precio de Iryo antiguo en: 1" in call("ver", "feb").output
    with pytest.raises(UsageError, match="hace 3 días"):
        call("comprar", "feb", "--viaje", "1", "--si", "--sin-esperar")
    assert opened == []


def test_recent_iryo_price_is_accepted(opened):
    iryo_plan(hours=1)
    call("comprar", "feb", "--viaje", "1", "--si", "--sin-esperar")
    assert len(opened) == 1 and "iryo.eu" in opened[0]


def test_iryo_page_with_both_directions_is_rejected():
    text = (Path(__file__).parent / "fixtures" / "iryo.txt").read_text()
    assert "ida y vuelta" in iryo.page_problem(text + "Viaje de vuelta\n", MADRID, BARCELONA, DAY)
    assert "varias fechas" in iryo.page_problem(text.replace("Ida 05 feb", "Ida 05 feb Vuelta 07 feb"), MADRID,
                                                BARCELONA, DAY)


@pytest.mark.parametrize("text, prices", [
    ("18:30 21:30 45,00 € Ahorra 10 €", [4500]), ("18:30 21:30 45,00 €\nAñade tu mascota desde 10,00 €", [4500]),
    ("18:30 21:30 Completo\nAñade tu mascota desde 10,00 €", []),
    ("18:30 21:30 Completo\n19:30 22:30 20,00 € 30,00 €", [2000]),
])
def test_iryo_other_amounts_are_not_fares(text, prices):
    assert [t.cheapest.total_cents for t in iryo.parse_text(text, MADRID, BARCELONA, DAY, 1)] == prices


def test_paid_outbound_leaves_the_return_free(opened, market):
    make()
    call("editar", "feb", "--viaje", "1", "--ida", "renfe:18:00")
    call("marcar", "feb", "--viaje", "1", "--tramo", "ida", "--estado", "pagado")
    market["back"] = 4500
    call("actualizar", "feb")
    item = trip()
    assert [(b["state"], b["total_cents"]) for b in item["bookings"]] == [("paid", 6000), ("planned", 4500)]
    call("editar", "feb", "--viaje", "1", "--vuelta", "renfe:18:00")
    assert trip()["bookings"][1]["operator"] == "renfe"
    with pytest.raises(UsageError, match="No se puede cambiar"):
        call("editar", "feb", "--viaje", "1", "--ida", "auto")


def test_budget_changes_only_the_pending_leg(opened, market):
    make()
    call("editar", "feb", "--viaje", "1", "--ida", "renfe:18:00")
    call("marcar", "feb", "--viaje", "1", "--tramo", "ida", "--estado", "pagado", "--localizador", "X1")
    for n in ("2", "3", "4"):
        call("editar", "feb", "--viaje", n, "--saltar")
    market["back"] = 2500
    call("actualizar", "feb")
    paid = trip()["bookings"][0]
    result = json.loads(call("optimizar", "feb", "--presupuesto", "90", "--aplicar", "--json").output)
    assert (result["locked_cents"], result["total_cents"], result["fits"]) == (6000, 8500, True)
    assert [list(t["trains"]) for t in result["trips"]] == [["back"]]
    assert trip()["bookings"][0] == paid and planner.total(trip()) == 8500


def test_return_can_be_bought_after_the_outbound_day(opened, monkeypatch):
    make()
    call("editar", "feb", "--viaje", "1", "--ida", "renfe:18:00")
    call("marcar", "feb", "--viaje", "1", "--tramo", "ida", "--estado", "pagado")
    monkeypatch.setattr("trenes.schedule.today", lambda: date(2027, 2, 6))
    call("comprar", "feb", "--viaje", "1", "--si", "--sin-esperar")
    assert len(opened) == 1 and "outboundDate=2027-02-07" in opened[0]


def test_declined_price_does_not_change_the_plan(opened, market):
    make()
    market["out"] = 5900
    call("comprar", "feb", input="s\nn\ns\np\n\nn\nn\n")
    first = trip()
    trains = purchase.trains_of(first, first["bookings"][0])
    assert sum(t.cheapest.total_cents for t in trains.values()) == first["bookings"][0]["total_cents"] == 9000


def test_two_bookings_of_one_operator_can_be_marked(opened):
    make("--operadores", "renfe", name="cruce", month="enero", back="lun")
    call("marcar", "cruce", "--viaje", "1", "--tramo", "ida", "--estado", "dudoso")
    call("marcar", "cruce", "--viaje", "1", "--tramo", "vuelta", "--estado", "pagado", "--localizador", "X1")
    assert [(b["state"], b["locator"]) for b in trip("cruce")["bookings"]] == [("unknown", None), ("paid", "X1")]


def test_failed_search_keeps_the_trains(opened, market):
    make()
    call("editar", "feb", "--viaje", "1", "--ida", "renfe:18:00")
    market["renfe"] = "upstream_unavailable"
    result = call("actualizar", "feb")
    assert "uso los precios anteriores" in result.output
    assert trip()["bookings"][0]["operator"] == "renfe"
    with pytest.raises(UsageError, match="no se ha podido comprobar"):
        call("comprar", "feb", "--viaje", "1", "--si", "--sin-esperar")


def test_cuenca_is_the_fast_station():
    assert resolve("Cuenca").code == "03208"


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


def test_arrival_limit(market):
    make("--llega-antes", "21:30")
    assert all(b["operator"] == "renfe" for t in store.load_plan("feb")["trips"] for b in t["bookings"])


def test_budget_is_applied_and_can_be_repeated(opened):
    make()
    before = copy.deepcopy(store.load_plan("feb"))
    assert json.loads(call("optimizar", "feb", "--presupuesto", "360", "--json").output)
    assert store.load_plan("feb") == before
    call("optimizar", "feb", "--presupuesto", "480", "--aplicar")
    call("optimizar", "feb", "--presupuesto", "360", "--aplicar")
    assert sum(planner.total(t) for t in store.load_plan("feb")["trips"]) <= 36000
    result = call("optimizar", "feb", "--presupuesto", "10")
    assert result.exit_code == 1 and "No cabe" in result.output
    assert "Pagos" in call("comparar", "feb").output


@pytest.mark.parametrize("extra", [(), ("--sin-maximo",)])
def test_late_train_cannot_be_chosen(opened, extra):
    make("--llega-antes", "21:30")
    call("marcar", "feb", "--viaje", "1", "--tramo", "ida", "--estado", "pagado", "--localizador", "X1")
    before = store.load_plan("feb")
    for n, leg in (("2", "--ida"), ("2", "--vuelta")):
        with pytest.raises(UsageError, match="llega a las 22:00 y el límite es 21:30"):
            call("editar", "feb", "--viaje", n, leg, "ouigo:19:00", *extra)
    assert store.load_plan("feb") == before


def chosen_plan(**rules):
    make()
    doc = store.load_plan("feb")
    doc.update(rules)
    return doc, doc["trips"][0]


def test_next_day_arrival_is_late(opened):
    doc, item = chosen_plan(arrive_by="23:00")
    train = item["trains"]["out"][0]
    train["arrival"] = "2027-02-06T00:30:00+01:00"
    with pytest.raises(UsageError, match="llega el sáb 6 feb a las 00:30 y el límite es vie 5 feb a las 23:00"):
        planner.pin(doc, item, "out", train["key"], no_limit=True)
    assert not item["pins"]


def test_train_with_changes_cannot_be_chosen_in_a_direct_plan(opened):
    doc, item = chosen_plan(direct=True)
    train = item["trains"]["out"][0]
    train["changes"] = 1
    with pytest.raises(UsageError, match="tiene transbordo y el plan es solo de trenes directos"):
        planner.pin(doc, item, "out", train["key"], no_limit=True)


@pytest.mark.parametrize("extra, accepted", [((), False), (("--sin-maximo",), True)])
def test_price_rise_on_refresh_respects_the_limit(opened, market, extra, accepted):
    make("--max", "55")
    call("marcar", "feb", "--viaje", "2", "--estado", "pagado", "--localizador", "X1")
    paid = trip(n=2)["bookings"]
    call("editar", "feb", "--viaje", "1", "--ida", "ouigo:19:00", *extra)
    market["out"] = 7000
    output = " ".join(call("actualizar", "feb").output.split())
    assert planner.is_complete(trip()) == accepted
    why = planner.problem(store.load_plan("feb"), trip(), "out")
    assert why == (None if accepted else "tu tren elegido cuesta 70,00\u00a0€ y supera el máximo")
    assert ("pendiente" in output) and trip(n=2)["bookings"] == paid


def test_later_arrival_stops_the_purchase(opened, market, monkeypatch):
    make("--llega-antes", "22:00")
    doc = store.load_plan("feb")
    doc["arrive_by"] = "21:30"
    planner.save(doc)
    assert trip()["bookings"][0]["operator"] == "ouigo"
    with pytest.raises(UsageError, match="la ida llega a las 22:00 y el límite es 21:30"):
        call("comprar", "feb", "--viaje", "1", "--si", "--sin-esperar")
    assert opened == []


def test_unchecked_iryo_is_not_a_saving(opened):
    make("--operadores", "iryo")
    result = call("optimizar", "feb", "--presupuesto", "100")
    assert "Iryo sin consultar" in result.output and "0 de 4 viajes" in result.output
    assert "Sobran" not in result.output and "Cabe en" not in result.output
    data = json.loads(call("optimizar", "feb", "--presupuesto", "100", "--json").output)
    assert (data["fits"], data["complete"], data["applied"]) == (None, False, False)
    assert data["coverage"] == {"trips": 4, "priced": 0}
    assert data["missing"][0]["directions"] == ["out", "back"]
    assert "Subtotal" in call("comparar", "feb").output


def test_partial_budget_needs_acceptance(opened):
    make()
    call("marcar", "feb", "--viaje", "1", "--estado", "pagado", "--localizador", "X1")
    doc = store.load_plan("feb")
    doc["trips"][3].update(trains={"out": [], "back": []}, bookings=[])
    planner.save(doc)
    paid = trip()["bookings"]
    with pytest.raises(UsageError, match=r"viaje 4 \(ida: Iryo sin consultar; vuelta: Iryo sin consultar\).*--parcial"):
        call("optimizar", "feb", "--presupuesto", "400", "--aplicar")
    assert store.load_plan("feb") == doc
    with pytest.raises(UsageError, match="--aplicar"):
        call("optimizar", "feb", "--presupuesto", "400", "--parcial")
    data = json.loads(call("optimizar", "feb", "--presupuesto", "400", "--aplicar", "--parcial", "--json").output)
    assert data["applied"] and data["coverage"] == {"trips": 4, "priced": 3}
    assert trip()["bookings"] == paid and trip(n=2)["pins"] and not trip(n=4)["bookings"]
    result = call("optimizar", "feb", "--presupuesto", "10")
    assert result.exit_code == 1 and "Solo los viajes con precio cuestan" in " ".join(result.output.split())


def test_watch_target_is_saved_and_alerts_once(opened, market, monkeypatch):
    make()
    sent = []
    monkeypatch.setattr(cli.watch, "notify", lambda *text: sent.append(text) or True)
    call("vigilar", "feb", "--una-vez", "--objetivo", "60")
    assert not sent and store.load_plan("feb")["watch"]["target_cents"] == 6000
    market.update(out=1500, back=1500)
    assert "Objetivo: 60,00" in call("vigilar", "feb", "--una-vez").output and len(sent) == 1
    assert "Sin cambios" in call("vigilar", "feb", "--una-vez").output and len(sent) == 1
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/bin/trenes")
    monkeypatch.setattr(cli.watch, "schedule", lambda name, every, program: "Vale.")
    started = []
    monkeypatch.setattr(cli.watch, "start", lambda name, program: started.append(
        store.load_plan(name).get("watch", {}).get("target_cents")) or len(started) < 3)
    monkeypatch.setattr(cli.watch, "scheduled", lambda: [cli.watch.Scheduled("feb", 6), cli.watch.Scheduled("gone", 6)])
    assert "baja a 60,00" in " ".join(call("vigilar", "feb").output.split())
    listed = call("vigilar").output
    assert "feb: cada 6 horas, objetivo 60,00" in listed and "gone: cada 6 horas\n" in listed
    assert "primera consulta empieza ahora" in " ".join(call("vigilar", "feb", "--objetivo", "0").output.split())
    assert "watch" not in store.load_plan("feb")
    assert "No he podido empezar" in call("vigilar", "feb", "--objetivo", "60").output
    assert started == [6000, None, 6000]
    monkeypatch.setattr(cli.watch, "unschedule", lambda name: True)
    call("vigilar", "feb", "--parar")
    assert store.load_plan("feb")["watch"]["target_cents"] == 6000
    call("vigilar", "feb", "--parar", "--objetivo", "0")
    assert "watch" not in store.load_plan("feb")


def test_watch_saving_is_saved_and_removed(opened, market, monkeypatch):
    make()
    monkeypatch.setattr(cli.watch, "notify", lambda *text: True)
    monkeypatch.setattr(cli.watch, "scheduled", lambda: [cli.watch.Scheduled("feb", 6)])
    call("vigilar", "feb", "--una-vez", "--ahorro", "12,5%", "--objetivo", "10")
    assert "objetivo 10,00\u00a0€, ahorro 12,5 %" in call("vigilar").output
    market["out"] = 3000
    assert "iniciales" in call("vigilar", "feb", "--una-vez").output
    call("vigilar", "feb", "--una-vez", "--objetivo", "0")
    settings = store.load_plan("feb")["watch"]
    assert settings["saving"] == {"percent": 12.5} and "target_cents" not in settings
    call("vigilar", "feb", "--una-vez", "--ahorro", "0")
    assert "watch" not in store.load_plan("feb")
    for wrong in ("mucho", "-3", "100%", "nan"):
        with pytest.raises(UsageError, match="No entiendo el ahorro"):
            call("vigilar", "feb", f"--ahorro={wrong}")
    with pytest.raises(UsageError, match="Di qué plan"):
        call("vigilar", "--ahorro", "10")


def test_watch_minimums_are_saved_and_survive_a_broken_history(opened, market, monkeypatch, home):
    make()
    monkeypatch.setattr(cli.watch, "notify", lambda *text: True)
    monkeypatch.setattr(cli.watch, "scheduled", lambda: [cli.watch.Scheduled("feb", 6)])
    call("vigilar", "feb", "--una-vez", "--minimos")
    assert "feb: cada 6 horas, mínimos" in call("vigilar").output
    (home / "history.db").write_text("broken" * 1000)
    market["out"] = 3000
    result = call("vigilar", "feb", "--una-vez")
    assert "No he comparado los mínimos" in result.output and "baja de" in result.output
    call("vigilar", "feb", "--una-vez", "--sin-minimos")
    assert "watch" not in store.load_plan("feb")


def test_watch_list_shows_the_last_checks_and_failures(opened, market, monkeypatch):
    make()
    shown = [True]
    monkeypatch.setattr(cli.watch, "notify", lambda *text: shown[0])
    monkeypatch.setattr(cli.watch, "scheduled", lambda: [cli.watch.Scheduled("feb", 6)])
    assert "ninguna consulta" in call("vigilar").output
    call("vigilar", "feb", "--una-vez")
    assert "Última consulta correcta: " in call("vigilar").output and "fallado" not in call("vigilar").output
    good = cli.watch.status("feb")["ok_at"]
    market["renfe"] = "blocked"
    call("vigilar", "feb", "--una-vez")
    assert "ha fallado: Renfe." in call("vigilar").output and cli.watch.status("feb")["ok_at"] == good
    market.update(renfe="ok", out=4000)
    call("vigilar", "feb", "--una-vez")
    shown[0] = False
    market["out"] = 3000
    assert "Revisa con `trenes ver feb`" in call("vigilar", "feb", "--una-vez").output
    assert "No he podido mostrar el último aviso" in call("vigilar").output

    def broken(*args, **kw):
        raise UpstreamError("sin red")

    monkeypatch.setattr(planner, "refresh", broken)
    with pytest.raises(UpstreamError):
        call("vigilar", "feb", "--una-vez")
    assert "ha fallado: sin red" in call("vigilar").output


def test_history_watch_and_calendar(opened, market, monkeypatch, tmp_path):
    make()
    sent = []
    monkeypatch.setattr(cli.watch, "notify", lambda *text: sent.append(text) or True)
    market["out"] = 4000
    assert "Viaje 1" in call("vigilar", "feb", "--una-vez").output and len(sent) == 1
    assert "Sin cambios" in call("vigilar", "feb", "--una-vez").output and len(sent) == 1
    assert "40,00" in call("historial", "feb").output
    with pytest.raises(UsageError, match="No hay viajes pagados"):
        call("calendario", "feb")
    call("marcar", "feb", "--viaje", "1", "--estado", "pagado")
    call("calendario", "feb", "--archivo", str(tmp_path / "x.ics"))
    assert (tmp_path / "x.ics").read_bytes().count(b"BEGIN:VEVENT") == 2


def test_paid_trip_cannot_be_skipped(opened):
    make()
    call("marcar", "feb", "--viaje", "1", "--estado", "pagado")
    with pytest.raises(UsageError, match="No se puede saltar"):
        call("editar", "feb", "--viaje", "1", "--saltar")
