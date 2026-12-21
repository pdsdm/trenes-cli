import copy
import shutil
import time
from datetime import date, datetime
from typing import Annotated, Optional, cast

import typer
from rich.markup import escape

from trenes.core.errors import TrenesError, UsageError
from trenes.core.models import euros, known
from trenes.core.plans import Plan, Saving, WatchSettings
from trenes.core.schedule import MADRID, day_text, parse_day
from trenes.monitoring import notifications, scheduler, watch
from trenes.planning import flexible, planner
from trenes.storage import store

from .alternatives import (
    difference_text,
    flexible_flags,
    flexible_operators,
    option_text,
    print_failed,
)
from .common import err, out, progress, remember
from .display import moment_text


def watch_prices(name: Annotated[Optional[str], typer.Argument(metavar="[PLAN]")] = None,
                 every: Annotated[int, typer.Option(
                     "--cada", min=scheduler.MIN_HOURS, max=scheduler.MAX_HOURS, help="Horas entre consultas.")] = 6,
                 target: Annotated[Optional[float], typer.Option(
                     "--objetivo", "--target", min=0, help="Avisa cuando un viaje cuesta esto o menos, en euros y para todos "
                     "los viajeros. Con 0 quitas el objetivo.")] = None,
                 saving: Annotated[Optional[str], typer.Option(
                     "--ahorro", "--saving", help="Avisa cuando un viaje baja esto desde el precio inicial: 10 (euros) o "
                     "15%. Con 0 lo quitas.")] = None,
                 lows: Annotated[Optional[bool], typer.Option(
                     "--minimos/--sin-minimos", help="Avisa cuando un tren del plan baja del precio más bajo que has "
                     "guardado.")] = None,
                 margin: Annotated[Optional[int], typer.Option(
                     "--flexible", min=0, max=flexible.MAX_DAYS, help="Busca también días antes o después de cada fecha y "
                     "avisa si merece la pena cambiar. Con 0 lo quitas.")] = None,
                 stop: Annotated[bool, typer.Option("--parar", help="Deja de vigilar el plan.")] = False,
                 once: Annotated[bool, typer.Option("--una-vez", help="Consulta ahora y avisa si hay cambios.")] = False,
                 ) -> None:
    """Consulta los precios cada pocas horas y avisa en este ordenador."""
    options = watch_options(target, saving, lows, margin)
    if options and not name:
        raise UsageError("Di qué plan: `trenes vigilar PLAN`.")
    if not name:
        items = scheduler.scheduled()
        for item in items:
            print(f"{item.plan}: cada {item.every_hours} horas{''.join(f', {x}' for x in watch_goals(item.plan))}")
            for line in watch_lines(item.plan):
                print(f"  {line}")
        if not items:
            print("No vigilas ningún plan. Empieza con `trenes vigilar PLAN`.")
        return
    if stop or not once:
        for line in schedule_watch(name, every, options, stop):
            out.print(line)
        return
    doc = store.load_plan(name)
    if options:
        set_watch(doc["name"], options)
    finished = check_once(doc["name"])
    if finished:
        scheduler.unschedule(doc["name"])


def schedule_watch(name: str, every: int, options: WatchSettings, stop: bool) -> list[str]:
    if stop:
        lines = [f"Ya no vigilo {name}." if scheduler.unschedule(name) else f"No vigilaba {name}."]
        if options:
            set_watch(name, options)
        return lines
    doc = store.load_plan(name)
    executable = shutil.which("trenes")
    if not executable:
        raise UsageError("No encuentro el comando trenes. Instálalo con `uv tool install .`.")
    lines = [scheduler.schedule(doc["name"], every, executable)]
    if options:
        set_watch(doc["name"], options)
    lines += watch_goal_lines(doc["name"])
    if scheduler.start(doc["name"], executable):
        lines.append("La primera consulta empieza ahora, en segundo plano. Para ver el resultado: `trenes vigilar`.")
    else:
        lines.append(f"No he podido empezar la primera consulta. Hazla con `trenes vigilar {doc['name']} --una-vez`.")
    lines.append(f"El ordenador tiene que estar encendido. Para terminar: `trenes vigilar {doc['name']} --parar`.")
    return lines


def parse_saving(text: str) -> Saving | None:
    clean = text.strip().replace(" ", "").replace(",", ".")
    percent = clean.endswith("%")
    try:
        value = float(clean.removesuffix("%").removesuffix("€"))
    except ValueError:
        value = -1
    if not 0 <= value < (100 if percent else 100_000):
        raise UsageError(f"No entiendo el ahorro {text!r}. Usa euros, por ejemplo 10, o un porcentaje, por ejemplo 15%.")
    if percent:
        return {"percent": value} if value else None
    return {"cents": round(value * 100)} if round(value * 100) else None


def watch_options(target: float | None, saving: str | None, lows: bool | None, margin: int | None) -> WatchSettings:
    options: WatchSettings = {}
    if target is not None:
        options |= {"target_cents": round(target * 100), "alerted": {}}
    if saving is not None:
        options |= {"saving": parse_saving(saving), "base": {}, "alerted": {}, "offered": {}}
    if lows is not None:
        options["lows"] = lows
    if margin is not None:
        options |= {"flexible": margin, "offered": {}}
    return options


def saving_text(saving: Saving) -> str:
    return euros(saving["cents"]) if "cents" in saving else f"{saving['percent']:g} %".replace(".", ",")


def watch_settings(name: str) -> WatchSettings:
    return (store.load_plan(name).get("watch") or {}) if store.existing_plan(name) else {}


def watch_goals(name: str) -> list[str]:
    saved = watch_settings(name)
    goals = []
    if cents := saved.get("target_cents"):
        goals.append(f"objetivo {euros(cents)}")
    if saving := saved.get("saving"):
        goals.append(f"ahorro {saving_text(saving)}")
    if saved.get("lows"):
        goals.append("mínimos")
    if days := saved.get("flexible"):
        goals.append(f"fechas a {days} día{'s' * (days > 1)}")
    return goals


def watch_goal_lines(name: str) -> list[str]:
    saved = watch_settings(name)
    lines = []
    if cents := saved.get("target_cents"):
        lines.append(f"Aviso si un viaje pendiente baja a {euros(cents)} o menos. "
                     f"Para quitarlo: `trenes vigilar {name} --objetivo 0`.")
    if saving := saved.get("saving"):
        lines.append(f"Aviso si un viaje pendiente baja {saving_text(saving)} o más desde el precio inicial. "
                     f"Para quitarlo: `trenes vigilar {name} --ahorro 0`.")
    if saved.get("lows"):
        lines.append("Aviso si un tren pendiente baja del precio más bajo que has guardado. "
                     f"Para quitarlo: `trenes vigilar {name} --sin-minimos`.")
    if days := saved.get("flexible"):
        lines.append(f"Busco también {days} día{'s' * (days > 1)} antes y después de cada fecha, con más consultas. "
                     f"Para quitarlo: `trenes vigilar {name} --flexible 0`.")
    return lines


def watch_lines(name: str) -> list[str]:
    saved = watch.status(name)
    if not saved:
        return ["Todavía no ha hecho ninguna consulta."]
    last, good = (saved.get(k) and moment_text(datetime.fromisoformat(saved[k])) for k in ("checked_at", "ok_at"))
    lines = [f"Última consulta correcta: {good or 'ninguna'}."]
    if saved.get("problem"):
        lines.append(f"La última consulta, {last}, ha fallado: {saved['problem']}")
    if saved.get("notified") is False:
        lines.append(f"No he podido mostrar el último aviso. Compruébalo con `trenes ver {name}`.")
    return lines


def set_watch(name: str, options: WatchSettings) -> None:
    with store.lock():
        doc = store.load_plan(name)
        settings = {**doc.pop("watch", {}), **options}
        if any(settings.get(k) for k in watch.GOALS):
            doc["watch"] = cast(WatchSettings, {k: v for k, v in settings.items() if v or k not in watch.GOALS})
        planner.save(doc)


def check_once(name: str) -> bool:
    try:
        return run_check(name)
    except TrenesError as error:
        watch.save_status(name, checked_at=datetime.now(MADRID).isoformat(timespec="seconds"), problem=error.message)
        raise


def low_events(doc: Plan) -> list[watch.Event]:
    try:
        return watch.lows(doc, datetime.now(MADRID))
    except TrenesError as error:
        err.print(f"[yellow]No he comparado los mínimos: {escape(error.message)}[/yellow]")
        return []


def date_events(doc: Plan) -> list[watch.Event]:
    settings, names = doc["watch"], flexible_operators(doc, None)
    explored, failed = flexible.explore(doc, settings["flexible"], names, progress)
    print_failed(failed)
    found, settings["offered"] = watch.other_dates(explored, bool(failed), settings.get("saving"), settings.get("offered", {}))
    flags = flexible_flags(doc, settings["flexible"], names)
    events = []
    for item, option in found:
        current = known(item.current)
        saving = euros(item.saving(option), option.choice.estimated or current.choice.estimated)
        events.append(watch.Event(
            "dates", option.n, current.total_cents, option.total_cents,
            f"Viaje {option.n} ({day_text(date.fromisoformat(item.trip['out']))}): otras fechas ahorran {saving}. "
            f"{option_text(item, option)}{difference_text(item, option)} "
            f"Revisa con `trenes cambios {doc['name']} --viaje {option.n}{flags}`."))
    return events


def run_check(name: str) -> bool:
    deadline = time.monotonic() + 120
    while True:
        try:
            with store.lock():
                doc = store.load_plan(name)
                before = copy.deepcopy(doc)
                planner.refresh(doc, [t for t in doc["trips"] if not t["skip"]], progress)
                events = watch.check(before, doc, now=datetime.now(MADRID))
                if doc.get("watch", {}).get("lows"):
                    events += low_events(doc)
                if doc.get("watch", {}).get("flexible"):
                    events += date_events(doc)
                planner.save(doc)
                remember(doc)
            break
        except store.BusyError:
            if time.monotonic() > deadline:
                raise
            time.sleep(5)
    moment = datetime.now(MADRID).isoformat(timespec="seconds")
    failed = watch.failed_operators(doc)
    watch.save_status(name, checked_at=moment, problem=f"{', '.join(o.capitalize() for o in failed)}." if failed else None,
                      **({} if failed else {"ok_at": moment}))
    for event in events:
        print(event.text)
    if events:
        more = f" Y {len(events) - 3} más." if len(events) > 3 else ""
        shown = notifications.notify(f"trenes: {name}", " ".join(e.text.rstrip(".") + "." for e in events[:3]) + more)
        watch.save_status(name, notified=shown)
        if not any("Revisa con" in e.text for e in events):
            print(f"Revisa con `trenes ver {name}`.")
        if not shown:
            err.print("[yellow]No he podido mostrar la notificación. El aviso está en este texto.[/yellow]")
    else:
        print("Sin cambios.")
    today = parse_day("hoy").isoformat()
    return not any(known(t[d]) >= today for t in doc["trips"] if not t["skip"] for d in planner.free_directions(t))
