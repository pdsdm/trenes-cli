import html
import math
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import time
import zlib
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from xml.parsers.expat import ExpatError

from trenes.core import discounts
from trenes.core.errors import TrenesError, UsageError
from trenes.core.models import euros
from trenes.core.schedule import day_text, today
from trenes.planning import advice, flexible, planner
from trenes.storage import history, store

LABEL = "es.trenes.vigilar"
MIN_HOURS, MAX_HOURS = 3, 24
FIRST_HOUR = 9
ANSWERED = ("ok", "no_trains")
NOT_ASKED = ("not_checked", "not_served")
MARKER = re.compile(rf" # {re.escape(LABEL)}\.({store.NAME.pattern}) (\d+)h")
NOTIFY_SCRIPT = ("on run argv", "display notification (item 2 of argv) with title (item 1 of argv)", "end run")
LOAD_TRIES = 5
GOALS = ("target_cents", "saving", "lows", "flexible")


@dataclass(frozen=True)
class Event:
    kind: str
    trip: int
    before_cents: int | None
    after_cents: int | None
    text: str
    locked_cents: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Scheduled:
    plan: str
    every_hours: int

    def to_dict(self) -> dict:
        return asdict(self)


def run(args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess:
    data = None if stdin is None else stdin.encode("utf-8", "surrogateescape")
    try:
        done = subprocess.run(args, input=data, capture_output=True, timeout=30)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(args, 127, "", str(error))
    return subprocess.CompletedProcess(args, done.returncode, done.stdout.decode("utf-8", "surrogateescape"),
                                       done.stderr.decode("utf-8", "replace"))


def _status(trip: dict, direction: str, operator: str) -> str:
    return trip["checks"][direction].get(operator, {}).get("status", "not_checked")


def _comparable(plan: dict, before: dict, after: dict) -> bool:
    for direction in planner.free_directions(after):
        for operator in plan["operators"]:
            pair = {_status(before, direction, operator), _status(after, direction, operator)}
            if not pair <= {*ANSWERED, *NOT_ASKED} or "ok" in pair and pair & {*NOT_ASKED}:
                return False
    return True


def _cents(bookings: list[dict]) -> int | None:
    return sum(b["total_cents"] for b in bookings) if bookings else None


def _price(trip: dict, bookings: list[dict]) -> str:
    return euros(_cents(bookings), any(planner.is_estimated(trip, b) for b in bookings))


def _sold_out(before: dict, after: dict) -> list[str]:
    texts = []
    for booking in planner.pending_bookings(before):
        for direction, key in booking["trains"].items():
            if _status(after, direction, booking["operator"]) not in ANSWERED:
                continue
            old, new = planner.train_of(before, direction, key), planner.train_of(after, direction, key)
            if old and not (new and new.cheapest):
                problem = "está completo" if new else "ya no está a la venta"
                texts.append(f"el {old.operator.capitalize()} de las {old.leaves:%H:%M} "
                             f"({planner.DIRECTION_WORDS[direction]}) {problem}")
    return texts


def _departed(trip: dict, now: datetime) -> bool:
    trains = [planner.train_of(trip, d, key) for b in planner.pending_bookings(trip) for d, key in b["trains"].items()]
    return any(t and t.leaves <= now for t in trains)


def _moved(old: dict, new: dict) -> str:
    was, now = _trains(old, planner.pending_bookings(old)), _trains(new, planner.pending_bookings(new))
    return f" Cambia el tren: antes {was}; ahora {now}." if was and was != now else ""


def compare(before: dict, after: dict, threshold_cents: int = 100, now: datetime | None = None) -> list[Event]:
    events = []
    same_party = discounts.cards_of(before) == discounts.cards_of(after)
    old_trips = {t["n"]: t for t in before["trips"]}
    for new in after["trips"]:
        old = old_trips.get(new["n"])
        if not old or (old["out"], old["back"]) != (new["out"], new["back"]):
            continue
        free = planner.free_directions(new)
        if old["skip"] or new["skip"] or not free or free != planner.free_directions(old) or now and _departed(old, now):
            continue
        comparable = _comparable(after, old, new)
        pending = planner.pending_bookings(new)
        was, total = _cents(planner.pending_bookings(old)), _cents(pending) if comparable else None
        bought = planner.locked_bookings(new)
        locked = _cents(bought) or 0
        word = planner.DIRECTION_WORDS[free[0]] if bought else ""
        leg, whose = (f" para la {word}", f"la {word} ") if bought else ("", "")
        before_text = _price(old, planner.pending_bookings(old))
        head = f"Viaje {new['n']} ({day_text(date.fromisoformat(new['out']))}): "
        events += [Event("sold_out", new["n"], was, total, head + text, locked) for text in _sold_out(old, new)]
        if not comparable or not same_party or was == total:
            continue
        if was is None:
            events.append(Event("found", new["n"], was, total, f"{head}ya hay trenes{leg}, por {_price(new, pending)}",
                                locked))
        elif total is None:
            events.append(Event("lost", new["n"], was, total,
                                f"{head}ya no hay trenes{leg} que cumplan el plan (antes {before_text})", locked))
        elif abs(total - was) >= threshold_cents:
            kind, verb = ("fell", "baja") if total < was else ("rose", "sube")
            text = f"{head}{whose}{verb} de {before_text} a {_price(new, pending)}"
            if bought:
                saving = f" Ahorras {euros(was - total)}." if total < was else ""
                text += (f".{saving} Total del viaje: {_price(new, new['bookings'])}, "
                         f"con {_price(new, bought)} ya comprometidos")
            if moved := _moved(old, new):
                text += f".{moved.removesuffix('.')}"
            events.append(Event(kind, new["n"], was, total, text, locked))
    return events


def _trains(trip: dict, bookings: list[dict]) -> str:
    legs = {d: planner.train_of(trip, d, key) for b in bookings for d, key in b["trains"].items()}
    return ", ".join(f"{planner.DIRECTION_WORDS[d]} {legs[d].operator.capitalize()} {legs[d].leaves:%H:%M}"
                     for d in planner.DIRECTIONS if legs.get(d))


def _sure(trip: dict) -> bool:
    return planner.is_complete(trip) and all(
        _status(trip, d, b["operator"]) == "ok" for b in planner.pending_bookings(trip) for d in b["trains"])


def needed(saving: dict, cents: int) -> int:
    return saving["cents"] if "cents" in saving else math.ceil(cents * saving["percent"] / 100)


def starting_prices(before: dict, after: dict, base: dict[str, dict]) -> dict[str, dict]:
    found, old_trips = {}, {t["n"]: t for t in before["trips"]}
    same_party = discounts.cards_of(before) == discounts.cards_of(after)

    def about(trip: dict) -> dict:
        return {"out": trip["out"], "back": trip["back"], "legs": list(planner.free_directions(trip)),
                "cards": list(discounts.cards_of(after))}

    for new in after["trips"]:
        number, facts = str(new["n"]), about(new)
        if number in base and {k: base[number][k] for k in facts} == facts:
            found[number] = base[number]
            continue
        old = old_trips.get(new["n"])
        sources = [old] if old and same_party and about(old) == facts else []
        source = next((t for t in [*sources, new] if not t["skip"] and facts["legs"] and _sure(t)), None)
        if source:
            found[number] = {**facts, "cents": _cents(planner.pending_bookings(source))}
    return found


def reached(before: dict, after: dict, settings: dict, now: datetime | None = None) -> tuple[list[Event], dict[str, dict]]:
    events, kept = [], {}
    target_cents, saving_goal = settings.get("target_cents") or 0, settings.get("saving")
    alerted, base = settings.get("alerted", {}), settings.get("base", {})
    old_trips = {t["n"]: t for t in before["trips"]}
    for new in after["trips"]:
        number, free = str(new["n"]), planner.free_directions(new)
        pending = planner.pending_bookings(new)
        if new["skip"] or not free or now and _departed(new, now):
            continue
        about = {"out": new["out"], "back": new["back"], "legs": free}
        last = alerted.get(number)
        if last and any(last[k] != v for k, v in about.items()):
            last = None
        sure, total = _sure(new), _cents(pending)
        start = base[number]["cents"] if saving_goal and number in base else None
        saving_limit = start - needed(saving_goal, start) if start is not None else 0
        if sure and total > max(target_cents, saving_limit):
            if last and any(_status(new, d, o) not in ANSWERED for d, o in last["operators"]):
                kept[number] = last
            continue
        if not sure or last and total >= last["cents"]:
            if last:
                kept[number] = last
            continue
        kept[number] = {**about, "cents": total, "operators": [[d, b["operator"]] for b in pending for d in b["trains"]]}
        old = old_trips.get(new["n"])
        same = old and (old["out"], old["back"]) == (new["out"], new["back"]) and planner.free_directions(old) == free
        same = same and discounts.cards_of(before) == discounts.cards_of(after)
        was = _cents(planner.pending_bookings(old)) if same and planner.is_complete(old) else None
        fell = was is not None and was > total
        locked = planner.locked_bookings(new)
        leg = f"la {planner.DIRECTION_WORDS[free[0]]} " if locked else ""
        price = _price(new, pending)
        change = f"baja de {_price(old, planner.pending_bookings(old))} a {price}" if fell else f"cuesta {price}"
        saved = total <= saving_limit
        saving = (f" Ahorras {euros(start - total)} respecto a los {euros(start)} iniciales." if saved else
                  f" Ahorras {euros(was - total)}." if fell else "")
        goal = f" Objetivo: {euros(target_cents)}." if total <= target_cents else ""
        events.append(Event("target" if goal else "saving", new["n"], was, total,
                            f"Viaje {new['n']} ({day_text(date.fromisoformat(new['out']))}): {leg}{change}."
                            f"{goal}{saving} Trenes: {_trains(new, pending)}."
                            f"{_moved(old, new) if same else ''} "
                            f"Revisa con `trenes ver {after['name']}`.", _cents(locked) or 0))
    return events, kept


def check(before: dict, after: dict, now: datetime | None = None) -> list[Event]:
    events, settings = compare(before, after, now=now), after.get("watch", {})
    if not settings.get("target_cents") and not settings.get("saving"):
        return events
    if settings.get("saving"):
        settings["base"] = starting_prices(before, after, settings.get("base", {}))
    hits, settings["alerted"] = reached(before, after, settings, now)
    done = {e.trip for e in hits}
    return hits + [e for e in events if e.kind in ("sold_out", "lost") or e.kind == "found" and e.trip not in done]


def lows(plan: dict, now: datetime | None = None) -> list[Event]:
    events, known = [], {}
    for trip in plan["trips"]:
        if trip["skip"] or not planner.free_directions(trip) or now and _departed(trip, now):
            continue
        legs = {d: (b["operator"], key) for b in planner.pending_bookings(trip) for d, key in b["trains"].items()}
        for direction, (operator, key) in legs.items():
            train = planner.train_of(trip, direction, key)
            if not train or not train.cheapest or _status(trip, direction, operator) != "ok":
                continue
            place = direction, operator
            if place not in known:
                known[place] = history.seen(*history.route_of(plan, direction), operator, plan["adults"], plan.get("cards"))
            rows = [r for r in known[place] if r.estimated == train.estimated]
            if not advice.enough(rows) or train.cheapest.total_cents >= (lowest := min(r.cents for r in rows)):
                continue
            total = train.cheapest.total_cents
            events.append(Event("low", trip["n"], lowest, total,
                                f"Viaje {trip['n']} ({day_text(date.fromisoformat(trip['out']))}): "
                                f"{planner.DIRECTION_WORDS[direction]} {operator.capitalize()} {train.leaves:%H:%M} por "
                                f"{euros(total, train.estimated)}, el precio más bajo que has guardado para esta ruta y este "
                                f"operador. El mínimo anterior era {euros(lowest, train.estimated)}. "
                                f"Revisa con `trenes aconsejar {plan['name']} --viaje {trip['n']}`."))
    return events


def other_dates(explored: list[flexible.TripOptions], failed: bool, saving: dict | None,
                offered: dict[str, dict]) -> tuple[list[tuple[flexible.TripOptions, flexible.Option]], dict[str, dict]]:
    found, kept = [], {}
    for item in explored:
        trip, number, free = item.trip, str(item.trip["n"]), list(planner.free_directions(item.trip))
        if not free:
            continue
        about = {"out": trip["out"], "back": trip["back"], "legs": free}
        last = offered.get(number)
        if last and any(last[k] != v for k, v in about.items()):
            last = None
        answered = all(_status(trip, d, o) in (*ANSWERED, *NOT_ASKED) for d in free for o in trip["checks"][d])
        if not item.current or not _sure(trip) or not answered:
            if last:
                kept[number] = last
            continue
        least = needed(saving, item.current.total_cents) if saving else 0
        good = [o for o in item.by_days() if o.moved and item.is_worth_it(o) and item.saving(o) >= least]
        best = min(good, key=lambda o: (o.total_cents, o.score), default=None)
        if best and (not last or best.total_cents < last["cents"]):
            found.append((item, best))
            kept[number] = {**about, "cents": best.total_cents}
        elif last and (best or failed):
            kept[number] = last
    return found, kept


def status_path(plan_name: str) -> Path:
    return store.home() / "watch" / f"{store.check_name(plan_name)}.json"


def status(plan_name: str) -> dict:
    return store.read_json(status_path(plan_name), {})


def save_status(plan_name: str, **values: object) -> None:
    store.write_json(status_path(plan_name), {**status(plan_name), **values})


def failed_operators(plan: dict) -> list[str]:
    first = today().isoformat()
    return [o for o in plan["operators"] if any(
        _status(t, d, o) not in (*ANSWERED, *NOT_ASKED)
        for t in plan["trips"] if not t["skip"] for d in planner.free_directions(t) if t[d] >= first)]


def notify(title: str, body: str) -> bool:
    title, body = title.replace("\0", ""), body.replace("\0", "")
    if sys.platform == "darwin":
        script = [part for line in NOTIFY_SCRIPT for part in ("-e", line)]
        return run(["osascript", *script, "--", title, body]).returncode == 0
    if sys.platform.startswith("linux"):
        return run(["notify-send", "--app-name=trenes", "--", title, html.escape(body, quote=False)]).returncode == 0
    return False


def _on_mac() -> bool:
    if sys.platform == "darwin":
        return True
    if sys.platform.startswith("linux"):
        return False
    raise UsageError("La vigilancia automática solo funciona en macOS y Linux.")


def _executable(text: str) -> str:
    path = shutil.which(text)
    if not path or not path.isprintable():
        raise UsageError(f"No encuentro el programa {text!r}. Instala trenes con `uv tool install`.")
    return os.path.abspath(path)


def _environment(executable: str) -> dict[str, str]:
    folders = [os.path.dirname(executable), str(Path.home() / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin",
               "/usr/bin", "/bin", "/usr/sbin", "/sbin", "/snap/bin"]
    env = {"PATH": ":".join(dict.fromkeys(folders))}
    if os.environ.get("TRENES_HOME") or os.environ.get("XDG_CONFIG_HOME"):
        env["TRENES_HOME"] = str(store.home().absolute())
    return env


def _log(plan_name: str) -> Path:
    folder = store.home().absolute() / "logs"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return folder / f"{plan_name}.log"


def _agents() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def _agent_path(plan_name: str) -> Path:
    return _agents() / f"{LABEL}.{plan_name}.plist"


def _agent(plan_name: str, every_hours: int, executable: str) -> dict:
    log = str(_log(plan_name))
    return {"Label": f"{LABEL}.{plan_name}", "ProgramArguments": [executable, "vigilar", plan_name, "--una-vez"],
            "StartInterval": every_hours * 3600, "EnvironmentVariables": _environment(executable),
            "StandardOutPath": log, "StandardErrorPath": log}


def _unload(plan_name: str) -> bool:
    return run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}.{plan_name}"]).returncode == 0


def _load(path: Path) -> None:
    for attempt in range(LOAD_TRIES):
        if attempt:
            time.sleep(0.5)
        done = run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(path)])
        if done.returncode == 0:
            return
    path.unlink(missing_ok=True)
    raise TrenesError(f"macOS no ha aceptado la vigilancia: {done.stderr.strip() or done.returncode}")


def _read_crontab() -> list[str]:
    done = run(["crontab", "-l"])
    if done.returncode == 0:
        return done.stdout.split("\n")
    if "no crontab" in done.stderr.lower():
        return [""]
    raise TrenesError(f"No se puede leer el crontab: {done.stderr.strip() or done.returncode}")


def _write_crontab(lines: list[str]) -> None:
    done = run(["crontab", "-"], "\n".join(lines))
    if done.returncode != 0:
        raise TrenesError(f"No se puede cambiar el crontab: {done.stderr.strip() or done.returncode}")


def _marked(line: str) -> Scheduled | None:
    _, found, tail = line.rpartition(f" # {LABEL}.")
    match = MARKER.fullmatch(found + tail)
    return Scheduled(match[1], int(match[2])) if match and not line.lstrip().startswith("#") else None


def _is_for(line: str, plan_name: str) -> bool:
    return (job := _marked(line)) is not None and job.plan == plan_name


def _cron_line(plan_name: str, every_hours: int, executable: str) -> str:
    env = {**_environment(executable), "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{os.getuid()}/bus"}
    log = str(_log(plan_name))
    if not all(text.isprintable() for text in (*env.values(), log)):
        raise UsageError("La carpeta de trenes tiene caracteres que el crontab no admite.")
    words = [f"{key}={shlex.quote(value)}" for key, value in env.items()]
    words += [shlex.quote(word) for word in (executable, "vigilar", plan_name, "--una-vez")]
    command = " ".join([*words, ">>", shlex.quote(log), "2>&1"]).replace("%", r"\%")
    hours = sorted((FIRST_HOUR + h) % 24 for h in range(0, 24, every_hours) if 24 - h >= MIN_HOURS)
    minute = zlib.crc32(plan_name.encode()) % 60
    return f"{minute} {','.join(map(str, hours))} * * * {command} # {LABEL}.{plan_name} {every_hours}h"


def schedule(plan_name: str, every_hours: int, executable: str) -> str:
    store.check_name(plan_name)
    if not MIN_HOURS <= every_hours <= MAX_HOURS:
        raise UsageError(f"Vigila cada {MIN_HOURS} horas como mínimo y cada {MAX_HOURS} como máximo.")
    mac = _on_mac()
    executable = _executable(executable)
    if mac:
        path = _agent_path(plan_name)
        data = plistlib.dumps(_agent(plan_name, every_hours, executable))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        _unload(plan_name)
        _load(path)
    else:
        line = _cron_line(plan_name, every_hours, executable)
        lines = [x for x in _read_crontab() if not _is_for(x, plan_name)]
        if lines and not lines[-1]:
            lines.pop()
        _write_crontab([*lines, line, ""])
    return f"El plan {plan_name!r} se comprueba cada {every_hours} horas."


def start(plan_name: str, executable: str) -> bool:
    store.check_name(plan_name)
    if _on_mac():
        return run(["launchctl", "kickstart", f"gui/{os.getuid()}/{LABEL}.{plan_name}"]).returncode == 0
    executable = _executable(executable)
    try:
        with open(_log(plan_name), "ab") as log:
            subprocess.Popen([executable, "vigilar", plan_name, "--una-vez"], stdin=subprocess.DEVNULL, stdout=log,
                             stderr=log, env={**os.environ, **_environment(executable)}, start_new_session=True)
    except OSError:
        return False
    return True


def unschedule(plan_name: str) -> bool:
    store.check_name(plan_name)
    if _on_mac():
        path = _agent_path(plan_name)
        existed = path.exists()
        path.unlink(missing_ok=True)
        return _unload(plan_name) or existed
    lines = _read_crontab()
    kept = [x for x in lines if not _is_for(x, plan_name)]
    if len(kept) == len(lines):
        return False
    _write_crontab(kept)
    return True


def scheduled() -> list[Scheduled]:
    if not _on_mac():
        return sorted(filter(None, map(_marked, _read_crontab())), key=lambda job: job.plan)
    jobs = []
    for path in sorted(_agents().glob(f"{LABEL}.*.plist")):
        try:
            agent = plistlib.loads(path.read_bytes())
            jobs.append(Scheduled(agent["Label"].removeprefix(f"{LABEL}."), agent["StartInterval"] // 3600))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, plistlib.InvalidFileException, ExpatError):
            continue
    return jobs
