from datetime import date
from pathlib import Path

import pytest

from trenes.core.errors import ApiChangedError
from trenes.core.stations import resolve
from trenes.operators import iryo

MADRID, BARCELONA = resolve("Madrid"), resolve("Barcelona")
DAY = date(2027, 2, 5)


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


def test_iryo_real_page():
    text = (Path(__file__).parents[1] / "fixtures" / "iryo.txt").read_text()
    trains = iryo.parse_text(text, MADRID, BARCELONA, DAY, 1)
    assert len(trains) == 15
    assert [(f"{t.leaves:%H:%M}", f"{t.arrives:%H:%M}", t.cheapest.total_cents) for t in (trains[0], trains[-1])] == [
        ("06:09", "09:25", 3642), ("20:22", "23:39", 3644)]
    assert iryo.page_dates(text) == {(5, 2)}
    assert iryo.page_problem(text, MADRID, BARCELONA, DAY) is None
    assert "Necesito el dom 7 feb" in iryo.page_problem(text, MADRID, BARCELONA, date(2027, 2, 7))
    assert "contrario" in iryo.page_problem(text, BARCELONA, MADRID, DAY)
    assert "2 adultos" in iryo.page_problem(text.replace("1 Adulto", "2 Adultos"), MADRID, BARCELONA, DAY)


def test_iryo_page_with_both_directions_is_rejected():
    text = (Path(__file__).parents[1] / "fixtures" / "iryo.txt").read_text()
    assert "ida y vuelta" in iryo.page_problem(text + "Viaje de vuelta\n", MADRID, BARCELONA, DAY)
    assert "varias fechas" in iryo.page_problem(text.replace("Ida 05 feb", "Ida 05 feb Vuelta 07 feb"), MADRID,
                                                BARCELONA, DAY)


@pytest.mark.parametrize("name, code", [("Ciudad Real", "37200"), ("Puertollano", "37700")])
def test_iryo_stops_between_madrid_and_sevilla(name, code):
    station = resolve(name)
    assert station.code_for("iryo") == code
    text = f"Madrid-Atocha → {name}"
    assert iryo.page_problem(text, MADRID, station, DAY) is None
    assert "contrario" in iryo.page_problem(text, station, MADRID, DAY)


def test_iryo_requires_the_full_name_of_ciudad_real():
    text = "Madrid-Atocha → Sevilla Santa Justa. Cambiar ciudad"
    assert "otra ruta" in iryo.page_problem(text, MADRID, resolve("Ciudad Real"), DAY)


@pytest.mark.parametrize("text, prices", [
    ("18:30 21:30 45,00 € Ahorra 10 €", [4500]), ("18:30 21:30 45,00 €\nAñade tu mascota desde 10,00 €", [4500]),
    ("18:30 21:30 Completo\nAñade tu mascota desde 10,00 €", []),
    ("18:30 21:30 Completo\n19:30 22:30 20,00 € 30,00 €", [2000]),
])
def test_iryo_other_amounts_are_not_fares(text, prices):
    assert [t.cheapest.total_cents for t in iryo.parse_text(text, MADRID, BARCELONA, DAY, 1)] == prices


def test_iryo_rechaza_destino_equivocado():
    texto = (Path(__file__).parents[1] / "fixtures" / "iryo.txt").read_text(encoding="utf-8")
    madrid, barcelona, valencia = map(resolve, ("Madrid", "Barcelona", "Valencia"))
    dia = date(2027, 2, 5)
    assert iryo.page_problem(texto, madrid, barcelona, dia) is None
    assert iryo.page_problem(texto, madrid, valencia, dia) is not None


def test_iryo_link_adds_the_return_leg():
    a, b = resolve("Madrid"), resolve("Valencia")
    one = iryo.link(a, b, date(2027, 2, 9), 2)
    both = iryo.link(a, b, date(2027, 2, 9), 2, date(2027, 2, 11))
    assert "inbound" not in one
    assert both.count("%22direction%22:%22inbound%22") == 1 and "%22departure%22:%222027-02-11%22" in both
    assert both.startswith(one.split("&origin")[0])


def test_iryo_link_carries_the_family_card_of_each_adult():
    a, b = resolve("Madrid"), resolve("Valencia")
    one = iryo.link(a, b, date(2027, 2, 9), 2, None, ["familia-general", None])
    assert "%22discountCards%22:%5B%7B%22code%22:%22FAM%22%7D%5D" in one
    assert "&discount=FAM&applyAllPassengers=false" in one
    special = iryo.link(a, b, date(2027, 2, 9), 1, None, ["familia-especial"])
    assert "%22code%22:%22FAMS%22" in special and "&discount=FAMS&" in special
    assert "&discount=%5B%5D" in iryo.link(a, b, date(2027, 2, 9), 1, None, [None])


def test_iryo_link_adds_children_and_babies():
    a, b = resolve("Madrid"), resolve("Valencia")
    url = iryo.link(a, b, date(2027, 2, 9), 1, None, [None], 1, 1)
    assert "%22type%22:%22CH%22" in url and "%22type%22:%22IN%22" in url and "passenger_3" in url
    assert "%22CH%22" not in iryo.link(a, b, date(2027, 2, 9), 1)
