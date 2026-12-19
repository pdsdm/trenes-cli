import copy
from datetime import date, datetime

import pytest

from trenes.core.schedule import MADRID, Rule
from trenes.core.stations import resolve
from trenes.monitoring import watch
from trenes.planning import planner
from trenes.storage import history


@pytest.fixture
def plan(market):
    doc = planner.new_plan("finde", resolve("Madrid"), resolve("Barcelona"), Rule.parse("vie@tarde"),
                           Rule.parse("dom@tarde"), [(date(2027, 2, 5), date(2027, 2, 7))], [], [None], None, "price",
                           ["renfe", "ouigo", "iryo"])
    planner.refresh(doc, doc["trips"])
    return doc


def again(plan):
    doc = copy.deepcopy(plan)
    planner.refresh(doc, doc["trips"])
    return doc


def kinds(events):
    return [e.kind for e in events]


def test_prices_fall_and_rise_at_the_threshold(plan, market):
    market["out"] = 4900
    after = again(plan)
    (event,) = watch.compare(plan, after)
    assert (event.kind, event.trip, event.before_cents, event.after_cents) == ("fell", 1, 9000, 8900)
    assert event.text == "Viaje 1 (vie 5 feb): baja de 90,00 € a 89,00 €"
    assert kinds(watch.compare(after, plan)) == ["rose"]
    assert watch.compare(plan, after, 101) == []
    assert watch.compare(plan, again(after), 0)[0].to_dict()["kind"] == "fell"
    assert watch.compare(plan, plan, 0) == []


@pytest.mark.parametrize("status", ["blocked", "upstream_unavailable", "api_changed", "something_new"])
def test_failed_search_gives_no_price_event(plan, market, status):
    market.update(renfe=status, out=1000)
    failed = again(plan)
    assert watch.compare(plan, failed) == []
    market["renfe"] = "ok"
    assert watch.compare(failed, again(failed)) == []


def test_total_failure_is_not_a_lost_match(plan):
    after = copy.deepcopy(plan)
    trip = after["trips"][0]
    trip["bookings"], trip["trains"] = [], {"out": [], "back": []}
    for direction in ("out", "back"):
        for operator in ("renfe", "ouigo"):
            trip["checks"][direction][operator]["status"] = "blocked"
    assert watch.compare(plan, after) == []


def test_first_search_and_new_iryo_data_are_not_comparable(plan):
    empty = copy.deepcopy(plan)
    empty["trips"][0].update(bookings=[], trains={"out": [], "back": []}, checks={"out": {}, "back": {}})
    assert watch.compare(empty, plan) == []
    after = copy.deepcopy(plan)
    after["trips"][0]["checks"]["out"]["iryo"]["status"] = "ok"
    after["trips"][0]["bookings"][0]["total_cents"] = 1
    assert watch.compare(plan, after) == []


def test_found_and_lost(plan):
    nothing = copy.deepcopy(plan)
    nothing["max_price_cents"] = 1
    planner.choose(nothing, nothing["trips"][0])
    assert kinds(watch.compare(plan, nothing)) == ["lost"]
    (event,) = watch.compare(nothing, plan)
    assert (event.kind, event.before_cents, event.after_cents) == ("found", None, 9000)


def sell(plan, remove=False):
    after = copy.deepcopy(plan)
    trip = after["trips"][0]
    if remove:
        trip["trains"]["out"] = [t for t in trip["trains"]["out"] if t["operator"] != "ouigo"]
    for train in trip["trains"]["out"]:
        if train["operator"] == "ouigo":
            train["available"] = False
    planner.choose(after, trip)
    return after


def test_sold_out(plan):
    events = watch.compare(plan, sell(plan))
    assert kinds(events) == ["sold_out", "rose"]
    assert events[0].text == "Viaje 1 (vie 5 feb): el Ouigo de las 19:00 (ida) está completo"
    assert "ya no está a la venta" in watch.compare(plan, sell(plan, remove=True))[0].text


def test_sold_out_needs_an_answer_from_its_own_operator(plan):
    after = sell(plan)
    after["trips"][0]["checks"]["out"]["renfe"]["status"] = "blocked"
    (event,) = watch.compare(plan, after)
    assert (event.kind, event.after_cents) == ("sold_out", None)
    after["trips"][0]["checks"]["out"]["ouigo"]["status"] = "blocked"
    assert watch.compare(plan, after) == []


def test_departed_train_is_not_sold_out(plan):
    after = sell(plan, remove=True)
    assert watch.compare(plan, after, now=datetime(2027, 2, 5, 19, 1, tzinfo=MADRID)) == []
    assert watch.compare(plan, after, now=datetime(2027, 2, 5, 18, 0, tzinfo=MADRID))


@pytest.mark.parametrize("state", ["opened", "paid", "unknown", "skip"])
def test_locked_and_skipped_trips_are_silent(plan, market, state):
    market["out"] = 1000
    after = again(plan)
    if state == "skip":
        after["trips"][0]["skip"] = True
    else:
        after["trips"][0]["bookings"][0]["state"] = state
    assert watch.compare(plan, after) == []
    assert watch.compare(after, plan) == []


@pytest.fixture
def half(plan, market):
    def make(bought, state="paid"):
        trip = plan["trips"][0]
        planner.pin(plan, trip, bought, "renfe:18:00")
        planner.choose(plan, trip)
        next(b for b in trip["bookings"] if bought in b["trains"])["state"] = state
        return plan
    return make


@pytest.mark.parametrize("state", planner.LOCKED)
@pytest.mark.parametrize("bought, pending, word", [("out", "back", "vuelta"), ("back", "out", "ida")])
def test_pending_leg_of_a_bought_trip_is_watched(half, market, state, bought, pending, word):
    market[pending] = 4000
    before = again(half(bought, state))
    market[pending] = 2500
    after = again(before)
    (event,) = watch.compare(before, after)
    assert (event.kind, event.before_cents, event.after_cents, event.locked_cents) == ("fell", 4000, 2500, 6000)
    assert event.text == (f"Viaje 1 (vie 5 feb): la {word} baja de 40,00\u00a0€ a 25,00\u00a0€. Ahorras 15,00\u00a0€. "
                          "Total del viaje: 85,00\u00a0€, con 60,00\u00a0€ ya comprometidos")
    (paid,) = [b for b in after["trips"][0]["bookings"] if bought in b["trains"]]
    assert (paid["state"], paid["total_cents"]) == (state, 6000)
    assert kinds(watch.compare(after, before)) == ["rose"]


def test_bought_leg_gives_no_events(half):
    before = half("out")
    after = copy.deepcopy(before)
    after["trips"][0]["trains"]["out"] = []
    after["trips"][0]["checks"]["out"]["renfe"]["status"] = "blocked"
    assert watch.compare(before, after) == []


def test_pending_return_is_watched_after_the_outbound_leaves(half, market):
    before = half("out")
    market["back"] = 2500
    after = again(before)
    assert kinds(watch.compare(before, after, now=datetime(2027, 2, 6, 9, 0, tzinfo=MADRID))) == ["fell"]
    assert watch.compare(before, after, now=datetime(2027, 2, 7, 19, 1, tzinfo=MADRID)) == []


def test_pending_return_found_lost_and_sold_out(half):
    before = half("out")
    after = copy.deepcopy(before)
    trip = after["trips"][0]
    for train in trip["trains"]["back"]:
        train["available"] = False
    planner.choose(after, trip)
    events = watch.compare(before, after)
    assert kinds(events) == ["sold_out", "lost"]
    assert events[1].text.endswith("ya no hay trenes para la vuelta que cumplan el plan (antes 40,00\u00a0€)")
    (event,) = watch.compare(after, before)
    assert event.text.endswith("ya hay trenes para la vuelta, por 40,00\u00a0€")


def aim(plan, cents):
    plan["watch"] = {"target_cents": cents, "alerted": {}}
    return plan


def next_check(plan, market, **prices):
    market.update(prices)
    after = again(plan)
    return after, watch.check(plan, after)


def test_target_alerts_once_for_each_lower_price(plan, market):
    plan, events = next_check(aim(plan, 7000), market, out=4500)
    assert events == []
    plan, (event,) = next_check(plan, market, out=2900)
    assert (event.kind, event.before_cents, event.after_cents) == ("target", 8500, 6900)
    text = event.text.replace("\xa0", " ")
    assert text == ("Viaje 1 (vie 5 feb): baja de 85,00 € a 69,00 €. Objetivo: 70,00 €. Ahorras 16,00 €. "
                    "Trenes: ida Ouigo 19:00, vuelta Ouigo 19:00. Revisa con `trenes ver finde`.")
    for price, expected in ((2900, []), (3000, []), (2900, []), (2500, ["target"]), (5000, []), (2900, ["target"])):
        plan, events = next_check(plan, market, out=price)
        assert kinds(events) == expected


def test_target_already_reached_at_the_first_check(plan, market):
    _, (event,) = next_check(aim(plan, 9000), market)
    assert event.kind == "target" and "cuesta 90,00" in event.text and "Ahorras" not in event.text


def test_a_failed_search_neither_repeats_nor_hides_a_target_alert(plan, market):
    plan, events = next_check(aim(plan, 7000), market, out=2900)
    assert kinds(events) == ["target"]
    failed = copy.deepcopy(plan)
    trip = failed["trips"][0]
    for direction in ("out", "back"):
        trip["checks"][direction]["ouigo"]["status"] = "blocked"
    assert watch.check(plan, failed) == []
    trip["bookings"][0]["total_cents"] = 100
    assert watch.check(plan, failed) == []
    assert next_check(failed, market)[1] == []
    fresh = aim(copy.deepcopy(failed), 7000)
    assert kinds(next_check(fresh, market)[1]) == ["target"]


def test_target_needs_every_leg_and_ignores_skipped_trips(plan, market):
    market["out"] = 1000
    for change in (lambda t: t.update(skip=True), lambda t: t["bookings"][0]["trains"].pop("back")):
        after = again(aim(copy.deepcopy(plan), 9000))
        change(after["trips"][0])
        assert "target" not in kinds(watch.check(plan, after))


def test_target_keeps_the_sold_out_alert(plan):
    after = aim(sell(plan), 100)
    assert "sold_out" in kinds(watch.check(plan, after))


def test_target_counts_only_the_pending_leg(half, market):
    _, (event,) = next_check(aim(half("out"), 3000), market, back=2000)
    assert event.kind == "target" and event.after_cents == 2000 and event.locked_cents


def test_a_changed_discount_is_not_a_price_change(plan, market):
    market["out"] = 2900
    after = again(plan)
    after["cards"] = ["dorada"]
    assert watch.compare(plan, after) == []
    (event,) = watch.check(plan, aim(after, 7000))
    assert event.kind == "target" and "cuesta" in event.text


def test_alert_shows_the_new_train(plan, market):
    market["out"] = 6100
    (event,) = watch.compare(plan, again(plan))
    assert event.text.endswith(". Cambia el tren: antes ida Ouigo 19:00, vuelta Ouigo 19:00; "
                               "ahora ida Renfe 18:00, vuelta Ouigo 19:00")


def test_failed_operators(plan, market):
    assert watch.failed_operators(plan) == []
    market["renfe"] = "blocked"
    assert watch.failed_operators(again(plan)) == ["renfe"]


def test_compare_does_not_change_the_plans(plan, market):
    market["out"] = 1000
    after = again(plan)
    copies = copy.deepcopy((plan, after))
    watch.compare(plan, after)
    assert copies == (plan, after)


def save_at_least(plan, **saving):
    plan["watch"] = {"saving": saving, "base": {}, "alerted": {}}
    return plan


@pytest.mark.parametrize("saving", [{"cents": 1000}, {"percent": 11}])
def test_small_falls_add_up_to_one_saving_alert(plan, market, saving):
    plan = save_at_least(plan, **saving)
    for price, expected in ((4500, []), (4000, ["saving"]), (4000, []), (4800, []), (5500, []), (4900, []),
                            (4000, ["saving"]), (3500, ["saving"])):
        plan, events = next_check(plan, market, out=price)
        assert kinds(events) == expected
    assert "Ahorras 15,00 € respecto a los 90,00 € iniciales." in events[0].text.replace("\xa0", " ")
    assert "Objetivo" not in events[0].text


def test_saving_and_target_work_together(plan, market):
    plan = save_at_least(plan, cents=5000)
    plan["watch"]["target_cents"] = 8500
    plan, (event,) = next_check(plan, market, out=4500)
    assert event.kind == "target"
    _, (event,) = next_check(plan, market, out=0)
    assert "Objetivo" in event.text and "iniciales" in event.text


def test_new_discount_or_bought_leg_restarts_the_saving(plan, market):
    plan, _ = next_check(save_at_least(plan, cents=1000), market)
    assert plan["watch"]["base"]["1"]["cents"] == 9000
    market["out"] = 2000
    after = again(plan)
    after["cards"] = ["dorada"]
    assert watch.check(plan, after) == [] and after["watch"]["base"]["1"]["cents"] == 6000


def test_failed_operator_is_not_a_starting_price_or_a_saving(plan, market):
    failed = again(save_at_least(plan, cents=1000))
    for direction in ("out", "back"):
        failed["trips"][0]["checks"][direction]["ouigo"]["status"] = "blocked"
    broken = copy.deepcopy(failed)
    assert watch.check(broken, failed) == [] and failed["watch"]["base"] == {}


def remember_trains(train, cents, count=10, operator="ouigo"):
    history.record([("MADRI", "BARCE", train(operator, date(2027, 3, 1 + n), "19:00", "22:00", cents + n))
                    for n in range(count)], 1, None, datetime(2027, 1, 10, tzinfo=MADRID))


def test_new_observed_minimum_alerts_once(plan, market, train):
    origin, destination = history.route_of(plan, "out")
    assert (origin, destination) == ("MADRI", "BARCE")
    remember_trains(train, 5000)
    assert watch.lows(plan) == []
    market["out"] = 4500
    after = again(plan)
    (event,) = watch.lows(after)
    assert (event.kind, event.before_cents, event.after_cents) == ("low", 5000, 4500)
    assert "ida Ouigo 19:00 por 45,00" in event.text and "aconsejar finde --viaje 1`" in event.text
    history.record_plan(after)
    assert watch.lows(after) == []


def test_observed_minimum_needs_data_and_an_answer(plan, market, train):
    market["out"] = 1000
    after = again(plan)
    remember_trains(train, 5000, count=9)
    remember_trains(train, 5000, operator="renfe")
    assert watch.lows(after) == []
    remember_trains(train, 5000)
    assert kinds(watch.lows(after)) == ["low"]
    after["trips"][0]["checks"]["out"]["ouigo"]["status"] = "blocked"
    assert watch.lows(after) == []
