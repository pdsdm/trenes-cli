import copy
from typing import Annotated, Any

import typer
from rich import box
from rich.markup import escape
from rich.table import Table

from trenes.core.errors import UsageError
from trenes.core.models import euros, known
from trenes.core.plans import Plan
from trenes.core.schedule import parse_day
from trenes.planning import optimizer, planner
from trenes.storage import store

from .common import Json, PlanName, emit, out
from .display import hours, show_plan


def saved_option(plan: Plan, outcome: optimizer.Outcome) -> None:
    for choice in outcome.choices:
        trip = planner.trip_number(plan, choice.n)
        for direction, key in choice.trains.items():
            if trip["pins"].get(direction) != key:
                trip["pins"][direction] = key
                trip["auto_pins"] = [*trip.get("auto_pins", []), direction]
        planner.choose(plan, trip)


def without_auto_pins(plan: Plan) -> Plan:
    clean = copy.deepcopy(plan)
    today = parse_day("hoy").isoformat()
    clean["trips"] = [t for t in clean["trips"] if t["out"] >= today or planner.is_locked(t)]
    for trip in clean["trips"]:
        for direction in trip.pop("auto_pins", []):
            trip["pins"].pop(direction, None)
    return clean


def print_missing(outcome: optimizer.Outcome) -> None:
    if outcome.complete:
        return
    out.print(f"[yellow]{outcome.priced} de {outcome.trips} viajes con precio completo.[/yellow]")
    for item in outcome.missing:
        out.print(f"[yellow]Falta el viaje {item.n}: {escape(item.reason)}.[/yellow]")


def fit_budget(name: str, budget: float, apply: bool, partial: bool) -> tuple[Plan, optimizer.Outcome]:
    if partial and not apply:
        raise UsageError("--parcial se usa con --aplicar.")
    with store.lock():
        doc = store.load_plan(name)
        outcome = optimizer.optimise(without_auto_pins(doc), round(budget * 100), since=parse_day("hoy"))
        if apply and outcome.fits and not outcome.complete and not partial:
            pending = "; ".join(f"viaje {m.n} ({m.reason})" for m in outcome.missing)
            raise UsageError(f"El plan está incompleto y no se ha guardado. Falta: {pending}. "
                             "Añade --parcial para guardar solo los viajes con precio.")
        if apply and outcome.fits:
            for trip in doc["trips"]:
                for direction in trip.pop("auto_pins", []):
                    trip["pins"].pop(direction, None)
            saved_option(doc, outcome)
            doc["budget_cents"] = outcome.budget_cents
            planner.save(doc)
    return doc, outcome


def budget_check(name: str, budget: float, apply: bool = False, partial: bool = False) -> dict[str, Any]:
    _, outcome = fit_budget(name, budget, apply, partial)
    return {**outcome.to_dict(), "applied": apply and outcome.fits}


def optimise(name: PlanName,
             budget: Annotated[float, typer.Option("--presupuesto", min=0, help="Euros para todo el plan y todos los viajeros.")],
             apply: Annotated[bool, typer.Option("--aplicar", help="Guarda esta combinación en el plan.")] = False,
             partial: Annotated[bool, typer.Option("--parcial", help="Con --aplicar, acepta un plan con viajes sin precio.")] = False,
             as_json: Json = False) -> None:
    """Busca los viajes más cómodos dentro de un presupuesto."""
    if as_json:
        return emit(budget_check(name, budget, apply, partial))
    doc, outcome = fit_budget(name, budget, apply, partial)
    if not outcome.fits:
        out.print(f"[red]No cabe en {euros(outcome.budget_cents)}.[/red] {'Lo más barato es' if outcome.complete else 'Solo los viajes con precio cuestan'} "
                  f"{euros(outcome.total_cents, outcome.estimated)}. Faltan {euros(outcome.short_cents)}.")
        print_missing(outcome)
        raise typer.Exit(1)
    preview = copy.deepcopy(doc)
    if not apply:
        saved_option(preview, outcome)
    show_plan(preview)
    print_missing(outcome)
    if not outcome.complete:
        out.print(f"Subtotal {euros(outcome.total_cents, outcome.estimated)} de {euros(outcome.budget_cents)}. "
                  "Todavía no se sabe si el plan completo cabe."
                  + ("" if apply else " Para guardar solo los viajes con precio, añade --aplicar --parcial."))
        return
    out.print(f"Cabe en {euros(outcome.budget_cents)}. Sobran {euros(known(outcome.budget_cents) - outcome.total_cents)}."
              + ("" if apply else " Para guardarlo, añade --aplicar."))


def frontier_of(name: str) -> list[optimizer.Outcome]:
    return optimizer.frontier(without_auto_pins(store.load_plan(name)), since=parse_day("hoy"))


def compare_data(name: str) -> list[dict[str, Any]]:
    return [o.to_dict() for o in frontier_of(name)]


def compare(name: PlanName, as_json: Json = False) -> None:
    """Compara combinaciones, de la más barata a la más cómoda."""
    if as_json:
        return emit(compare_data(name))
    options = frontier_of(name)
    table = Table("Total" if options[0].complete else "Subtotal", "Horas de tren", "Transbordos", "Pagos", box=box.SIMPLE_HEAD, pad_edge=False)
    for option in options:
        table.add_row(euros(option.total_cents, option.estimated), hours(option.minutes), str(option.changes),
                      str(option.payments))
    out.print(table)
    print_missing(options[0])
    out.print(f"Elige una con `trenes optimizar {name} --presupuesto TOTAL --aplicar{'' if options[0].complete else ' --parcial'}`.")
