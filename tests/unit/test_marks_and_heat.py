from datetime import date

from trenes.cli.display import best_marks
from trenes.cli.search import HEAT, heat_colour, heat_legend, heat_limits
from trenes.planning import prices

DAY = date(2027, 2, 5)


def test_one_mark_among_tied_fastest(train):
    trains = [train("renfe", DAY, "08:00", "09:54", 3000), train("ouigo", DAY, "09:00", "10:54", 1500),
              train("renfe", DAY, "10:00", "12:00", 1000)]
    cheap, quick = best_marks(trains)
    assert cheap == trains[2].key
    assert quick == trains[1].key


def test_no_marks_when_all_equal(train):
    trains = [train("renfe", DAY, "08:00", "10:00", 3000), train("renfe", DAY, "10:00", "12:00", 3000)]
    assert best_marks(trains) == (None, None)


def test_no_marks_with_one_train(train):
    assert best_marks([train("renfe", DAY, "08:00", "10:00", 3000)]) == (None, None)


def quote_rows(train, cents):
    rows = []
    for n, value in enumerate(cents):
        day = date(2027, 2, n + 1)
        quote = prices.Quote("renfe", "ok", train("renfe", day, "18:00", "21:00", value))
        rows.append(prices.DayPrice(day, [quote]))
    return rows


def test_heat_scale(train):
    rows = quote_rows(train, [2000, 4000, 5000])
    limits = heat_limits(rows)
    assert limits is not None
    assert [heat_colour(c, limits) for c in (2000, 4000, 5000)] == list(HEAT)
    legend = heat_legend(rows)
    assert legend and "barato" in legend and "caro hasta 50,00" in legend


def test_heat_off_when_prices_equal(train):
    rows = quote_rows(train, [2000, 2000, 2000])
    assert heat_limits(rows) is None and heat_legend(rows) is None
