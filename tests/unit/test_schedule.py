from datetime import date, datetime

import pytest

from trenes.core.errors import UsageError
from trenes.core.schedule import Rule, Window, expand, month_range, parse_day


@pytest.fixture(autouse=True)
def now(monkeypatch):
    monkeypatch.setattr("trenes.core.schedule.today", lambda: date(2027, 1, 20))


def test_month_of_weekends():
    trips = expand(Rule.parse("viernes@tarde"), Rule.parse("sun@18:00-23:30"), *month_range("2027-02"))
    assert trips == [(date(2027, 2, d), date(2027, 2, d + 2)) for d in (5, 12, 19, 26)]


def test_return_can_be_in_the_next_month():
    assert expand(Rule.parse("sat"), Rule.parse("mon"), *month_range("2027-02"))[-1] == (
        date(2027, 2, 27), date(2027, 3, 1))


def test_past_dates_are_removed():
    assert expand(Rule.parse("fri"), None, *month_range("2027-01")) == [
        (date(2027, 1, 22), None), (date(2027, 1, 29), None)]


def test_spanish_words():
    assert str(Window.parse("mañana")) == "06:00-13:59"
    assert Rule.parse("Miércoles@noche").weekday == 2


@pytest.mark.parametrize("text", ["fry@16:00-21:00", "fri@21:00-16:00", "fri@25:00-26:00", "fri@late"])
def test_bad_rules(text):
    with pytest.raises(UsageError):
        Rule.parse(text)


@pytest.mark.parametrize("text, day", [
    ("viernes", date(2027, 1, 22)), ("wed", date(2027, 1, 20)), ("5/2", date(2027, 2, 5)),
    ("19/1", date(2028, 1, 19)), ("05/02/2027", date(2027, 2, 5)), ("mañana", date(2027, 1, 21)),
])
def test_day_formats(text, day):
    assert parse_day(text) == day


def test_parts_cover_the_full_day():
    windows = [Window.parse(p) for p in ("madrugada", "mañana", "tarde", "noche")]
    moments = [datetime(2027, 2, 5, m // 60, m % 60) for m in range(24 * 60)]
    assert all(any(w.contains(x) for w in windows) for x in moments)
