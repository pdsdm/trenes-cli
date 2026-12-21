import copy
import random
from datetime import date, datetime, time, timedelta
from itertools import product
from time import perf_counter

import pytest

from trenes.core.errors import UsageError
from trenes.core.models import Fare, Train
from trenes.core.schedule import MADRID
from trenes.planning import planner
from trenes.planning.optimizer import frontier, optimise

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


def booked(cents, state, trains=None):
    return [{"operator": "ouigo", "trains": trains or {"out": "gone"}, "total_cents": cents, "state": state,
             "locator": None, "updated": None}]


def money(item):
    return sum(b["total_cents"] for b in item["bookings"] if b["state"] in planner.LOCKED)


def ways(plan, item, arrive_by):
    sides = []
    free = planner.free_directions(item)
    for way in free:
        day = date.fromisoformat(item[way])
        limit = arrive_by.get(way)
        sides.append([t for t in planner.candidates(plan, item, way) if limit is None or (
            t.arrives.date() == day and t.arrives.time() <= limit)])
    found = []
    for trains in product(*sides):
        whole = {way: planner.train_of(item, way, key) for b in item["bookings"] if b["state"] in planner.LOCKED
                 for way, key in b["trains"].items()} | dict(zip(free, trains))
        if whole.get("back") and whole["back"].leaves <= whole["out"].arrives:
            continue
        joined = len(trains) == 2 and trains[0].operator == trains[1].operator and planner.one_booking(
            item, trains[0].operator)
        payments = 1 if joined else len(trains)
        pain = sum(t.minutes * 20 + t.changes * 1000 for t in trains) * plan["adults"] + payments * 300
        found.append((sum(t.cheapest.total_cents for t in trains), pain))
    return found


def brute(plan, arrive_by):
    locked = sum(money(t) for t in plan["trips"] if not t["skip"])
    options = {t["n"]: ways(plan, t, arrive_by) for t in plan["trips"] if not t["skip"] and planner.free_directions(t)}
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
        if rng.random() < .4:
            legs = rng.choice([[d] for d in planner.directions(item)] + [planner.directions(item)])
            if all(item["trains"][d] for d in legs):
                item["bookings"] = booked(rng.randrange(1000, 9000), rng.choice((*planner.LOCKED, "planned")),
                                          {d: rng.choice(item["trains"][d])["key"] for d in legs})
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


@pytest.mark.parametrize("state", planner.LOCKED)
@pytest.mark.parametrize("bought, pending", [("out", "back"), ("back", "out")])
def test_pending_leg_of_a_bought_trip_is_optimised(state, bought, pending):
    sunday = FRIDAY + timedelta(days=2)
    days = {"out": FRIDAY, "back": sunday}
    sides = {bought: [ride("renfe", days[bought], "10:00", 150, 6000)],
             pending: [ride("ouigo", days[pending], "10:00", 150, 2500), ride("iryo", days[pending], "12:00", 140, 4000)]}
    item = trip(1, sides["out"], sides["back"])
    item["bookings"] = booked(6000, state, {bought: sides[bought][0]["key"]})
    result = optimise(plan_of(item), 9000)
    assert (result.locked_cents, result.total_cents, result.fits) == (6000, 8500, True)
    assert [c.trains for c in result.choices] == [{pending: sides[pending][0]["key"]}]


@pytest.mark.parametrize("bought, reason", [("out", "ninguna vuelta sale después de que llegue la ida"),
                                            ("back", "ninguna ida llega antes de que salga la vuelta")])
def test_pending_leg_must_connect_with_the_bought_one(bought, reason):
    item = trip(1, [ride("ouigo", FRIDAY, "10:00", 180, 1000)], [ride("ouigo", FRIDAY, "12:00", 180, 1000)])
    item["back"] = item["out"]
    item["bookings"] = booked(1000, "paid", {bought: item["trains"][bought][0]["key"]})
    result = optimise(plan_of(item), 9000)
    assert (result.total_cents, result.missing[0].reason) == (1000, reason)


def test_past_pending_leg_is_not_chosen():
    sunday = FRIDAY + timedelta(days=2)
    item = trip(1, [ride("renfe", FRIDAY, "10:00", 150, 6000)], [ride("ouigo", sunday, "10:00", 150, 2500)])
    item["bookings"] = booked(6000, "paid", {"out": item["trains"]["out"][0]["key"]})
    assert optimise(plan_of(item), 9000, since=sunday).total_cents == 8500
    late = optimise(plan_of(item), 9000, since=sunday + timedelta(days=1))
    assert (late.total_cents, late.choices, late.missing) == (6000, [], [])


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


@pytest.mark.perf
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


def every_pair(plan, item):
    out, back = planner.candidates(plan, item, "out"), planner.candidates(plan, item, "back")
    pairs = [(a, b) for a in out for b in back if b.leaves > a.arrives]
    return min(pairs, key=lambda pair: planner._score(plan["prefer"], pair, plan["adults"], planner.payments(item, pair)),
               default=None)


def assert_same_choice(plan, item):
    best = every_pair(plan, item)
    planner.choose(plan, item)
    chosen = {d: key for b in item["bookings"] for d, key in b["trains"].items()}
    assert chosen == ({"out": best[0].key, "back": best[1].key} if best else {})
    assert planner.total(item) == (sum(t.cheapest.total_cents for t in best) if best else None)
    assert len(item["bookings"]) == (planner.payments(item, best) if best else 0)


@pytest.mark.parametrize("prefer", planner.PREFERENCES)
@pytest.mark.parametrize("shape", ["random", "correlated", "convex"])
def test_fast_choice_equals_every_pair(shape, prefer):
    plan = big_plan(shape)
    plan["prefer"], plan["trips"] = prefer, plan["trips"][:2]
    for item in plan["trips"]:
        assert_same_choice(plan, item)


def test_fast_choice_equals_every_pair_in_small_plans():
    rng = random.Random(11)
    shop_change = date(2027, 1, 23)
    for _ in range(1500):
        day = rng.choice((FRIDAY, shop_change))
        gap = rng.choice((0, 1, 2))

        def side(on):
            return [ride(rng.choice(planner.OPERATORS), on, f"{rng.randrange(6, 24):02}:00", rng.choice((120, 180, 600)),
                         rng.choice((2000, 2300, 3000)), rng.choice((0, 1))) for _ in range(rng.randint(0, 6))]
        item = trip(1, side(day), side(day + timedelta(days=gap)), day)
        item["back"] = (day + timedelta(days=gap)).isoformat()
        for way in ("out", "back"):
            if item["trains"][way] and rng.random() < .2:
                item["pins"][way] = rng.choice(item["trains"][way])["key"]
        plan = plan_of(item, adults=rng.randint(1, 3), max_price_cents=rng.choice((None, 2300)))
        plan["prefer"] = rng.choice(planner.PREFERENCES)
        assert_same_choice(plan, item)


def test_return_that_leaves_when_the_outbound_arrives_is_refused():
    item = trip(1, [ride("ouigo", FRIDAY, "10:00", 120, 1000), ride("ouigo", FRIDAY, "08:00", 120, 5000)],
                [ride("ouigo", FRIDAY, "12:00", 120, 1000)])
    item["back"] = item["out"]
    planner.choose(plan_of(item), item)
    assert item["bookings"][0]["trains"]["out"].endswith("08:00")


@pytest.mark.perf
def test_choice_for_a_month_is_fast():
    plan = big_plan("random")

    def median(action):
        times = []
        for _ in range(3):
            start = perf_counter()
            for item in plan["trips"]:
                action(plan, item)
            times.append(perf_counter() - start)
        return sorted(times)[1]
    slow, fast = median(every_pair), median(planner.choose)
    print(f"every pair {slow * 1000:.0f} ms, choose {fast * 1000:.0f} ms, {slow / fast:.1f}x")
    assert fast < slow / 3
