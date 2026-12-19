import copy
import os
import plistlib
import shutil
import subprocess
from datetime import date, datetime

import pytest

from trenes import history, planner, watch
from trenes.errors import TrenesError, UsageError
from trenes.schedule import MADRID, Rule
from trenes.stations import resolve

HOSTILE = '"; $(touch pwned) `id` \' & <b>x</b> %'


class System:
    def __init__(self):
        self.calls, self.crontab, self.broken, self.fail = [], None, False, {}

    def __call__(self, args, stdin=None):
        self.calls.append(args)
        code, out, err = self.fail.get(args[1], 0), "", ""
        if args[0] == "crontab":
            if self.broken:
                code, err = 1, "permission denied"
            elif args[1] == "-":
                self.crontab = stdin
            elif self.crontab is None:
                code, err = 1, "no crontab for ana"
            else:
                out = self.crontab
        return subprocess.CompletedProcess(args, code, out, err)


@pytest.fixture(autouse=True)
def system(monkeypatch, tmp_path):
    fake = System()
    monkeypatch.setattr(watch, "run", fake)
    monkeypatch.setattr(watch.time, "sleep", lambda _: None)
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    return fake


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(watch.sys, "platform", "darwin")


@pytest.fixture
def linux(monkeypatch):
    monkeypatch.setattr(watch.sys, "platform", "linux")


@pytest.fixture
def program(tmp_path):
    path = tmp_path / "my bin's 100%" / "trenes"
    path.parent.mkdir()
    path.write_text('#!/bin/sh\nprintf "%s\\n" "$TRENES_HOME" "$@"\n')
    path.chmod(0o755)
    return str(path)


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


def test_notify_passes_text_as_arguments(system, mac):
    assert watch.notify("-e " + HOSTILE, HOSTILE + "\0")
    (args,) = system.calls
    assert args[-3:] == ["--", "-e " + HOSTILE, HOSTILE]
    assert not any("pwned" in a for a in args[:-2])
    system.fail["-e"] = 127
    assert watch.notify("a", "b") is False


def test_notify_on_linux_and_elsewhere(system, linux, monkeypatch):
    assert watch.notify("--help", "<b>1 & 2</b>")
    assert system.calls[0][-3:] == ["--", "--help", "&lt;b&gt;1 &amp; 2&lt;/b&gt;"]
    monkeypatch.setattr(watch.sys, "platform", "win32")
    assert watch.notify("a", "b") is False
    with pytest.raises(UsageError):
        watch.scheduled()


@pytest.mark.parametrize("name", ["../x", "a b", "a\n* * * * * id", "$(id)", "-x", "a;id", "a%b", "", "a\n"])
def test_hostile_plan_names_are_refused(system, linux, program, name):
    with pytest.raises(UsageError):
        watch.schedule(name, 6, program)
    with pytest.raises(UsageError):
        watch.unschedule(name)
    assert system.calls == []


@pytest.mark.parametrize("hours", [0, -3, 2, 25])
def test_hours_limits(system, mac, program, hours):
    with pytest.raises(UsageError):
        watch.schedule("finde", hours, program)
    assert system.calls == []


def test_unknown_program_is_refused(system, mac, tmp_path):
    with pytest.raises(UsageError):
        watch.schedule("finde", 6, str(tmp_path / "none"))
    assert system.calls == []


def test_launch_agent(system, mac, program, tmp_path):
    assert "cada 6 horas" in watch.schedule("finde", 6, program)
    path = tmp_path / "user/Library/LaunchAgents/es.trenes.vigilar.finde.plist"
    agent = plistlib.loads(path.read_bytes())
    assert agent["Label"] == "es.trenes.vigilar.finde"
    assert agent["ProgramArguments"] == [program, "vigilar", "finde", "--una-vez"]
    assert agent["StartInterval"] == 21600
    assert agent["StandardOutPath"] == agent["StandardErrorPath"] == str(tmp_path / "logs/finde.log")
    assert (tmp_path / "logs").is_dir()
    assert agent["EnvironmentVariables"]["TRENES_HOME"] == str(tmp_path)
    assert {os.path.dirname(program), "/usr/bin"} <= set(agent["EnvironmentVariables"]["PATH"].split(":"))
    assert system.calls == [["launchctl", "bootout", f"gui/{os.getuid()}/es.trenes.vigilar.finde"],
                            ["launchctl", "bootstrap", f"gui/{os.getuid()}", str(path)]]
    if plutil := shutil.which("plutil"):
        assert subprocess.run([plutil, "-lint", path], capture_output=True).returncode == 0
    (path.parent / "es.trenes.vigilar.bad.plist").write_text("<plist><")
    (path.parent / "com.other.plist").write_text("x")
    assert watch.scheduled() == [watch.Scheduled("finde", 6)]
    system.fail["bootout"] = 3
    assert watch.unschedule("finde") is True
    assert not path.exists() and (path.parent / "com.other.plist").exists()
    assert watch.unschedule("finde") is False


def test_refused_launch_agent_leaves_no_file(system, mac, program, tmp_path):
    system.fail["bootstrap"] = 5
    with pytest.raises(TrenesError):
        watch.schedule("finde", 6, program)
    assert list((tmp_path / "user/Library/LaunchAgents").iterdir()) == []


def test_first_check_starts_now_on_mac(system, mac, program):
    assert watch.start("finde", program) is True
    assert system.calls == [["launchctl", "kickstart", f"gui/{os.getuid()}/es.trenes.vigilar.finde"]]
    system.fail["kickstart"] = 3
    assert watch.start("finde", program) is False


def test_first_check_starts_now_on_linux(linux, program, tmp_path, monkeypatch):
    started, popen = [], subprocess.Popen
    monkeypatch.setattr(watch.subprocess, "Popen", lambda *args, **options: started.append(popen(*args, **options)))
    assert watch.start("finde", program) is True
    assert started[0].wait(10) == 0
    assert (tmp_path / "logs/finde.log").read_text().splitlines() == [str(tmp_path), "vigilar", "finde", "--una-vez"]


OTHER = ("# mine\r\n\n  MAILTO=ana@example.com  \n0 5 * * * backup\t%d \x0c\x85 \udcff\n"
         "# 0 1 * * * x # es.trenes.vigilar.finde 6h\n1 1 * * * y # es.trenes.vigilar.finde 6h extra\n")


def test_crontab_keeps_every_other_line(system, linux, program):
    system.crontab = OTHER
    watch.schedule("finde", 6, program)
    watch.schedule("finde-2", 12, program)
    watch.schedule("finde", 8, program)
    assert system.crontab.startswith(OTHER)
    assert system.crontab.count("\n") == OTHER.count("\n") + 2
    assert watch.scheduled() == [watch.Scheduled("finde", 8), watch.Scheduled("finde-2", 12)]
    assert watch.unschedule("finde") is True
    assert watch.scheduled() == [watch.Scheduled("finde-2", 12)]
    assert watch.unschedule("finde-2") is True
    assert system.crontab == OTHER
    count = len(system.calls)
    assert watch.unschedule("finde") is False
    assert system.calls[count:] == [["crontab", "-l"]]


def test_crontab_without_final_newline_or_empty(system, linux, program):
    system.crontab = "0 5 * * * backup"
    watch.schedule("finde", 6, program)
    assert system.crontab.startswith("0 5 * * * backup\n")
    system.crontab = None
    assert watch.scheduled() == []
    watch.schedule("finde", 6, program)
    assert system.crontab.count("\n") == 1 and system.crontab.endswith("\n")


def test_unreadable_crontab_is_never_overwritten(system, linux, program):
    system.broken = True
    for action in (lambda: watch.schedule("finde", 6, program), lambda: watch.unschedule("finde")):
        with pytest.raises(TrenesError):
            action()
    assert ["crontab", "-"] not in system.calls


@pytest.mark.parametrize("every", range(3, 25))
def test_cron_hours_are_never_closer_than_the_minimum(linux, program, every):
    hours = [int(h) for h in watch._cron_line("finde", every, program).split()[1].split(",")]
    assert all(b - a >= 3 for a, b in zip(hours, [*hours[1:], hours[0] + 24]))


def test_cron_command_survives_the_shell(linux, program, tmp_path, monkeypatch):
    home = tmp_path / HOSTILE.replace("/", "")
    monkeypatch.setenv("TRENES_HOME", str(home))
    line = watch._cron_line("finde", 6, program)
    command = line.split(" ", 5)[5]
    assert "%" not in command.replace(r"\%", "")
    subprocess.run(["/bin/sh", "-c", command.replace(r"\%", "%")], cwd=tmp_path, check=True)
    assert (home / "logs/finde.log").read_text().splitlines() == [str(home), "vigilar", "finde", "--una-vez"]
    assert not (tmp_path / "pwned").exists()


def test_run_reports_a_missing_program(monkeypatch):
    monkeypatch.undo()
    assert watch.run(["/nonexistent/program"]).returncode == 127
    assert watch.run(["/bin/cat"], "a\r\n\udcff").stdout == "a\r\n\udcff"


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
