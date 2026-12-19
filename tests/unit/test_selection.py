from datetime import date

from trenes.core.models import useful
from trenes.planning import planner

DAY = date(2027, 2, 5)


def test_worse_connections_are_hidden(train):
    direct = train("ouigo", DAY, "10:00", "13:00", 3000)
    slow, early, full = (train("renfe", DAY, a, b, c) for a, b, c in (
        ("09:00", "14:00", 4000), ("06:00", "09:00", 4000), ("11:00", "12:30", 2000)))
    slow.changes = early.changes = full.changes = 1
    full.available = False
    assert useful([direct, slow, early, full]) == [direct, early]


def test_best_counts_time_and_changes(train):
    day = date(2027, 2, 5)
    slow, fast = train("ouigo", day, "10:00", "16:00", 3000), train("renfe", day, "10:00", "13:00", 4000)
    assert min((slow, fast), key=lambda t: planner._score("best", (t,), 1)) is fast
    assert min((slow, fast), key=lambda t: planner._score("price", (t,), 1)) is slow
