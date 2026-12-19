import json
import stat
import webbrowser

import pytest
from typer.testing import CliRunner

from trenes import cli, planner, store
from trenes.cli import common
from trenes.errors import UsageError
from trenes.operators import iryo as iryo_shop

run = CliRunner()


def call(*args, **kw):
    return run.invoke(cli.app, list(args), catch_exceptions=False, **kw)


@pytest.fixture
def plan(market):
    store.save_people({"pep": {"name": "Pep", "surname": "Uno"}, "ana": {"name": "Ana", "surname": "Dos"}})
    result = call("plan", "Madrid", "Barcelona", "--out", "fri@16:00-21:00", "--back", "sun@18:00-23:30", "--month",
                  "2027-02", "--for", "pep,ana", "--name", "feb", "--json")
    assert result.exit_code == 0
    return market


@pytest.fixture
def opened(monkeypatch):
    urls = []
    monkeypatch.setattr(webbrowser, "open", lambda url: urls.append(url) or True)
    monkeypatch.setattr(common, "need_terminal", lambda command: None)
    return urls


def states(name="feb"):
    return [b["state"] for t in store.load_plan(name)["trips"] for b in t["bookings"]]


def test_plan_takes_the_cheapest_train(plan):
    doc = store.load_plan("feb")
    assert [planner.total(t) for t in doc["trips"]] == [9000] * 4
    assert all(len(t["bookings"]) == 1 for t in doc["trips"])
    assert stat.S_IMODE(store.plan_path("feb").stat().st_mode) == 0o600


def test_plan_does_not_replace(plan):
    with pytest.raises(UsageError, match="ya existe"):
        call("plan", "Madrid", "Barcelona", "--out", "fri", "--month", "2027-02", "--name", "feb")


def test_price_limit_is_for_one_person(market):
    call("plan", "Madrid", "Barcelona", "--out", "fri", "--month", "2027-02", "--adults", "2", "--max-price", "24",
         "--name", "low")
    assert all(not t["bookings"] for t in store.load_plan("low")["trips"])


def test_failure_is_visible(market):
    market["renfe"] = "blocked"
    result = call("plan", "Madrid", "Barcelona", "--out", "fri", "--month", "2027-02", "--name", "gap")
    assert "renfe ida: consulta rechazada" in result.output


def test_edit_pin_and_skip(plan):
    call("edit", "feb", "--trip", "1", "--out", "renfe:18:00")
    first = store.load_plan("feb")["trips"][0]
    assert [b["operator"] for b in first["bookings"]] == ["renfe", "ouigo"]
    call("edit", "feb", "--trip", "1", "--out", "auto", "--skip")
    first = store.load_plan("feb")["trips"][0]
    assert first["skip"] and len(first["bookings"]) == 1


def test_buy_records_each_state(plan, opened):
    result = call("buy", "feb", input="s\np\nABC123\nn\nd\np\n\n")
    assert result.exit_code == 0
    assert states() == ["paid", "failed", "unknown", "paid"]
    assert store.load_plan("feb")["trips"][0]["bookings"][0]["locator"] == "ABC123"
    assert len(opened) == 4 and "first_name%5D=Pep" in opened[0]


def test_paid_booking_never_opens_again(plan, opened):
    call("buy", "feb", "--trip", "1", input="s\np\n\n")
    with pytest.raises(UsageError, match="No hay compras"):
        call("buy", "feb", "--trip", "1")
    plan["out"] = 100
    call("refresh", "feb")
    assert planner.total(store.load_plan("feb")["trips"][0]) == 9000
    with pytest.raises(UsageError, match="No se puede cambiar"):
        call("edit", "feb", "--trip", "1", "--out", "renfe:18:00")


def test_interrupted_purchase_needs_a_check(plan, opened):
    call("buy", "feb", "--trip", "1", "--yes", "--no-wait")
    assert states()[0] == "opened"
    with pytest.raises(UsageError, match="No hay compras"):
        call("buy", "feb", "--trip", "1")
    call("mark", "feb", "--trip", "1", "--state", "failed")
    call("buy", "feb", "--trip", "1", "--yes", "--no-wait")
    assert len(opened) == 2


def test_higher_price_stops_without_approval(plan, opened):
    plan["out"] = 7000
    call("buy", "feb", "--trip", "1", input="y\nn\n")
    assert opened == [] and states()[0] == "planned"
    with pytest.raises(UsageError, match="precio ha pasado"):
        call("buy", "feb", "--trip", "1", "--yes", "--no-wait")
    assert opened == []


def test_dry_run_has_no_names(plan, opened):
    result = call("buy", "feb", "--dry-run")
    assert opened == [] and "Pep" not in result.output and "outboundServiceId" in result.output


def test_iryo_prices_enter_the_plan(plan, opened, monkeypatch):
    monkeypatch.setattr(iryo_shop, "read_clipboard", lambda: "18:30 21:15 12,00 €")
    call("iryo", "feb", "--trip", "1", input="\ns\nm\n20:00-22:45 10\n\n")
    first = store.load_plan("feb")["trips"][0]
    assert [b["operator"] for b in first["bookings"]] == ["iryo", "iryo"]
    assert planner.total(first) == 4400
    call("refresh", "feb")
    assert planner.total(store.load_plan("feb")["trips"][0]) == 4400


def test_search_json(market):
    data = json.loads(call("search", "Madrid", "Barcelona", "-d", "2027-02-05", "--json").output)
    assert {r["operator"]: r["status"] for r in data["out"]} == {"renfe": "ok", "ouigo": "ok", "iryo": "not_checked"}


def test_no_match_says_why(market):
    result = call("plan", "Madrid", "Barcelona", "--out", "fri", "--month", "2027-02", "--max-price", "24", "--name", "low")
    assert "desde 50,00\u00a0€" in result.output and "4 viajes pendientes" in result.output


def test_best_counts_time_and_changes(train):
    from datetime import date
    day = date(2027, 2, 5)
    slow, fast = train("ouigo", day, "10:00", "16:00", 3000), train("renfe", day, "10:00", "13:00", 4000)
    assert min((slow, fast), key=lambda t: planner._score("best", (t,), 1)) is fast
    assert min((slow, fast), key=lambda t: planner._score("price", (t,), 1)) is slow


def test_cards_of_people_reach_the_plan_and_the_link(market, opened):
    call("personas", "añadir", "ana", "--nombre", "Ana", "--apellidos", "Dos", "--descuento", "Familia Numerosa General")
    call("people", "add", "pep", "--name", "Pep", "--surname", "Uno", "--discount", "ninguno")
    call("plan", "Madrid", "Barcelona", "--ida", "viernes@tarde", "--mes", "febrero", "--para", "ana,pep", "--nombre", "f")
    assert store.load_plan("f")["cards"] == ["familia-general", None]
    result = call("comprar", "f", "--viaje", "1", "--si", "--sin-esperar")
    assert "passengers%5B0%5D%5Bcard_type%5D=FAM3" in opened[0] and "%5B1%5D%5Bcard_type" not in opened[0]
    assert "número del carné de ana" in result.output


def test_discount_list():
    from trenes.discounts import parse_list
    assert parse_list("especial", 2) == (2, ["familia-especial"] * 2)
    assert parse_list("general,ninguno", None) == (2, ["familia-general", None])
    with pytest.raises(UsageError, match="3 adultos y 2 descuentos"):
        parse_list("general,ninguno", 3)


def test_renfe_round_trip_in_two_shops_needs_two_bookings(market):
    call("plan", "Madrid", "Barcelona", "--ida", "vie", "--vuelta", "lun", "--mes", "enero", "--operadores", "renfe",
         "--nombre", "cruce")
    assert [len(t["bookings"]) for t in store.load_plan("cruce")["trips"]] == [2, 1]


@pytest.mark.parametrize("args, problem", [
    (["Madrid", "Madrid", "-d", "5/2"], "iguales"), (["Madrid", "Barcelona"], "Falta la fecha"),
    (["Madrid", "Barcelona", "-d", "1/1/2026"], "ya ha pasado"),
    (["Madrid", "Barcelona", "-d", "5/2", "--desde", "22:00", "--hasta", "08:00"], "posterior"),
])
def test_bad_searches(market, args, problem):
    with pytest.raises(UsageError, match=problem):
        call("buscar", *args)


def test_search_with_only_iryo_does_not_say_no_trains(market):
    result = call("buscar", "Madrid", "Barcelona", "-d", "5/2", "--operadores", "iryo")
    assert "sin resultados" in result.output and "no hay trenes" not in result.output


@pytest.mark.parametrize("width", [80, 100, 160])
def test_plan_table_never_cuts_the_total(market, monkeypatch, width):
    call("plan", "Madrid", "Barcelona", "--ida", "viernes@tarde", "--vuelta", "domingo@noche", "--mes", "2027-02",
        "--nombre", "feb")
    call("marcar", "feb", "--viaje", "1", "--estado", "pagado", "--localizador", "ABC123")
    monkeypatch.setattr(common.out, "_width", width)
    text = call("ver", "feb").output
    assert all(len(line) <= width for line in text.splitlines())
    assert text.count("90,00\u00a0€") == 4 and "pagado ABC123" in text
    assert ("Ida y vuelta" in text) == (width < 160)


def test_calendar_in_a_missing_folder_is_a_clear_error(market, tmp_path):
    call("plan", "Madrid", "Barcelona", "--ida", "viernes@tarde", "--mes", "2027-02", "--nombre", "feb")
    result = run.invoke(cli.app, ["calendario", "feb", "--todo", "--archivo", str(tmp_path / "no" / "x.ics")])
    assert isinstance(result.exception, UsageError) and "carpeta" in result.exception.message


def test_opening_renfe_says_what_to_set_in_the_form(market, opened):
    search = ("buscar", "Madrid", "Barcelona", "-d", "2027-02-05", "--abrir", "renfe")
    result = call(*search, "--adultos", "2")
    assert "Marca «Solo ida». Pon 2 personas." in result.stderr and len(opened) == 1
    assert "Solo ida" not in call(*search, "-r", "2027-02-07").stderr
    assert "Solo ida" in call("buscar", "Madrid", "Barcelona", "-d", "2027-01-22", "-r", "2027-01-26",
                              "--abrir", "renfe").stderr
    assert len(opened) == 4
