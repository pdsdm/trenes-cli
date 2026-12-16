import copy
import random
from datetime import date, datetime, time, timedelta
from itertools import product
from time import perf_counter

import pytest

from trenes import planner
from trenes.errors import UsageError
from trenes.models import Fare, Train
from trenes.optimizer import frontier, optimise
from trenes.schedule import MADRID

FRIDAY = date(2027, 2, 5)


def ride(operator, day, leaves, minutes, cents, changes=0):
    start = datetime.combine(day, time.fromisoformat(leaves), MADRID)
    end = start + timedelta(minutes=minutes)
    return Train(operator, leaves.replace(":", ""), operator, start.isoformat(), end.isoformat(), "A", "B", changes,
                 True, [Fare("basic", cents)]).to_dict()


def trip(n, out, back=None, day=FRIDAY):
    return {"n": n, "out": day.isoformat(), "back": (day + timedelta(days=2)).isoformat() if back is not None else None,
            "skip": False, "pins": {}, "trains": {"out": out, "back": back or []}, "checks": {"out": {}, "back": {}},
            "bookings": []}


def plan_of(*trips, adults=1, max_price_cents=None, direct=False):
    return {"operators": ["renfe", "ouigo", "iryo"], "adults": adults, "max_price_cents": max_price_cents,
            "direct": direct, "prefer": "best", "trips": list(trips)}


def booked(cents, state):
    return [{"operator": "ouigo", "trains": {}, "total_cents": cents, "state": state, "locator": None, "updated": None}]


def ways(plan, item, arrive_by):
    sides = []
    for way in planner.directions(item):
        day = date.fromisoformat(item[way])
        limit = arrive_by.get(way)
        sides.append([t for t in planner.candidates(plan, item, way) if limit is None or (
            t.arrives.date() == day and t.arrives.time() <= limit)])
    found = []
    for trains in product(*sides):
        if len(trains) == 2 and trains[1].leaves <= trains[0].arrives:
            continue
        joined = len(trains) == 2 and trains[0].operator == trains[1].operator and planner.one_booking(
            item, trains[0].operator)
        payments = 1 if joined else len(trains)
        pain = sum(t.minutes * 20 + t.changes * 1000 for t in trains) * plan["adults"] + payments * 300
        found.append((sum(t.cheapest.total_cents for t in trains), pain))
    return found


def brute(plan, arrive_by):
    locked = sum(planner.total(t) for t in plan["trips"] if not t["skip"] and planner.is_locked(t))
    options = {t["n"]: ways(plan, t, arrive_by) for t in plan["trips"] if not t["skip"] and not planner.is_locked(t)}
    totals = {(locked + sum(c for c, _ in combo), sum(p for _, p in combo))
              for combo in product(*(o for o in options.values() if o))}
    return totals, {n for n, o in options.items() if not o}


def random_plan(rng):
    trips = []
    for n in range(1, rng.randint(1, 4) + 1):
        day = FRIDAY + timedelta(weeks=n)

        def side(on):
            return [ride(rng.choice(planner.OPERATORS), on, f"{hour:02}:{rng.randrange(60):02}",
                         rng.randrange(100, 400, 5), rng.randrange(1000, 9000, rng.choice((1, 500))),
                         rng.choice((0, 0, 1)))
                    for hour in rng.sample(range(6, 24), rng.randint(0 if rng.random() < .2 else 1, 4))]
        item = trip(n, side(day), side(day + timedelta(days=2)) if rng.random() < .8 else None, day)
        if rng.random() < .15:
            item["back"], item["trains"]["back"] = item["out"], side(day)
        if rng.random() < .15:
            item["bookings"] = booked(rng.randrange(1000, 9000), rng.choice(("opened", "paid", "unknown", "planned")))
        item["skip"] = rng.random() < .1
        trips.append(item)
    return plan_of(*trips, adults=rng.randint(1, 3), max_price_cents=rng.choice((None, None, 6000)),
                   direct=rng.random() < .1)


def test_matches_brute_force():
    rng = random.Random(7)
    short = 0
    for _ in range(600):
        plan = random_plan(rng)
        arrive_by = rng.choice(({}, {"out": time(22)}, {"out": time(23), "back": time(21, 30)}))
        totals, empty = brute(plan, arrive_by)
        low, high = min(totals)[0], max(totals)[0]
        budget = rng.randint(max(0, low - 1000), high + 500)
        before = copy.deepcopy(plan)
        result = optimise(plan, budget, arrive_by)
        assert plan == before
        inside = [t for t in totals if t[0] <= budget]
        wanted = min(inside, key=lambda t: (t[1], t[0])) if inside else min(totals)
        assert (result.total_cents, result.discomfort) == wanted
        assert result.fits == bool(inside)
        assert result.short_cents == max(0, wanted[0] - budget)
        assert {m.n for m in result.missing} == empty
        short += not inside
        line = frontier(plan, arrive_by)
        assert 1 <= len(line) <= 5
        assert (line[0].total_cents, line[0].discomfort) == min(totals)
        assert (line[-1].total_cents, line[-1].discomfort) == min(totals, key=lambda t: (t[1], t[0]))
        for a, b in zip(line, line[1:]):
            assert a.total_cents < b.total_cents and a.discomfort > b.discomfort
        for option in line:
            assert not any(t != (option.total_cents, option.discomfort) and t[0] <= option.total_cents
                           and t[1] <= option.discomfort for t in totals)
    assert 50 < short < 550


def test_spends_the_budget_where_it_saves_most_time():
    def item(n, fast):
        return trip(n, [ride("ouigo", FRIDAY, "10:00", 300, 2000), ride("ouigo", FRIDAY, "12:00", fast, 5000)])
    result = optimise(plan_of(item(1, 200), item(2, 120)), 7000)
    assert [c.trains["out"][-5:] for c in result.choices] == ["10:00", "12:00"]
    assert (result.total_cents, result.minutes, result.fits) == (7000, 420, True)


def test_locked_money_counts_and_skipped_does_not():
    paid, skipped = trip(1, []), trip(2, [])
    paid["bookings"], skipped["bookings"], skipped["skip"] = booked(4000, "paid"), booked(9000, "paid"), True
    result = optimise(plan_of(paid, skipped, trip(3, [ride("renfe", FRIDAY, "10:00", 120, 3000)])), 6500)
    assert (result.locked_cents, result.total_cents, result.short_cents, result.fits) == (4000, 7000, 500, False)
    assert [c.n for c in result.choices] == [3]


def test_arrival_after_midnight_is_late():
    late, early = ride("renfe", FRIDAY, "22:00", 150, 1000), ride("renfe", FRIDAY, "19:00", 240, 5000)
    result = optimise(plan_of(trip(1, [late, early]), trip(2, [late])), 99999, {"out": time(23)})
    assert [c.trains["out"] for c in result.choices] == [early["key"]]
    assert [(m.n, m.reason) for m in result.missing] == [(2, "ida: ningún tren llega antes de las 23:00")]


def test_pin_is_respected_and_iryo_needs_two_payments():
    sunday = FRIDAY + timedelta(days=2)
    out = [ride("iryo", FRIDAY, "10:00", 150, 3000), ride("ouigo", FRIDAY, "11:00", 150, 3000)]
    back = [ride("iryo", sunday, "10:00", 150, 3000), ride("ouigo", sunday, "11:00", 150, 3000)]
    item = trip(1, out, back)
    free = optimise(plan_of(item), 6000).choices[0]
    assert free.trains == {"out": out[1]["key"], "back": back[1]["key"]} and free.payments == 1
    item["pins"] = {"out": out[0]["key"], "back": back[0]["key"]}
    assert optimise(plan_of(item), 6000).choices[0].payments == 2


def test_back_must_leave_after_out_arrives():
    item = trip(1, [ride("ouigo", FRIDAY, "10:00", 180, 1000)], [ride("ouigo", FRIDAY, "12:00", 180, 1000)])
    item["back"] = item["out"]
    assert optimise(plan_of(item), 9000).missing[0].reason == "ninguna vuelta sale después de que llegue la ida"


def test_nothing_to_choose_and_bad_input():
    assert optimise(plan_of(), 0).fits
    assert frontier(plan_of(trip(1, [])))[0].missing[0].n == 1
    with pytest.raises(UsageError):
        optimise(plan_of(), -1)
    with pytest.raises(UsageError):
        frontier(plan_of(), points=0)


def big_plan(shape):
    rng = random.Random(shape)
    trips = []
    for n in range(1, 32):
        day = FRIDAY + timedelta(days=3 * n)

        def side(on):
            rides = []
            for i in range(60):
                minutes = rng.randint(150, 600)
                cents = {"random": rng.randint(900, 15000), "correlated": 20000 - minutes * 20 + rng.randint(0, 400),
                         "convex": 3_000_000 // minutes + rng.randint(0, 300)}[shape]
                rides.append(ride(rng.choice(planner.OPERATORS), on, f"{6 + i // 4:02}:{i % 4 * 15:02}", minutes, cents,
                                  rng.choice((0, 0, 1))))
            return rides
        trips.append(trip(n, side(day), side(day + timedelta(days=2)), day))
    return plan_of(*trips)


@pytest.mark.parametrize("shape", ["random", "correlated", "convex"])
def test_a_month_of_daily_trips_is_fast(shape):
    plan = big_plan(shape)
    ends = frontier(plan, points=2)
    low, high = ends[0].total_cents, ends[-1].total_cents
    slowest = 0
    for share in (1, 10, 35, 50, 75, 95):
        budget = low + (high - low) * share // 100
        start = perf_counter()
        result = optimise(plan, budget)
        slowest = max(slowest, perf_counter() - start)
        assert result.fits and len(result.choices) == 31
    start = perf_counter()
    assert len(frontier(plan)) == 5
    print(f"{shape}: optimise {slowest:.2f} s, frontier {perf_counter() - start:.2f} s")
    assert slowest < 30
