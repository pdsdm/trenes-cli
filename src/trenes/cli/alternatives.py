import copy
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Any, Optional

import typer
from rich import box
from rich.markup import escape
from rich.table import Table

from trenes.core import discounts
from trenes.core.errors import UsageError
from trenes.core.models import euros, known
from trenes.core.plans import Direction, Plan
from trenes.core.schedule import day_text, parse_day
from trenes.planning import flexible, planner
from trenes.storage import store

from .common import (
    Adults,
    Babies,
    Children,
    Destination,
    Direct,
    Discounts,
    For,
    Fresh,
    Json,
    OneTrip,
    Operators,
    Origin,
    PlanName,
    emit,
    operator_list,
    out,
    progress,
    remember,
)
from .display import hours, show_plan, train_text
from .plans import create_plan


def flexible_operators(plan: Plan, text: str | None) -> list[str]:
    names = operator_list(text) if text else plan.get("flexible", {}).get("operators", plan["operators"])
    if outside := [o for o in names if o not in plan["operators"]]:
        raise UsageError(f"El plan no usa {', '.join(outside)}. Sus operadores son {', '.join(plan['operators'])}.")
    return names


def option_text(item: flexible.TripOptions, option: flexible.Option) -> str:
    parts = []
    for direction, key in option.choice.trains.items():
        if item.current and item.current.choice.trains[direction] == key:
            continue
        train = known(planner.train_of(option.trip, direction, key))
        old = planner.train_of(item.trip, direction, item.current.choice.trains[direction]) if item.current else None
        moved = option.trip[direction] != item.trip[direction]
        before = (f" en lugar del {day_text(date.fromisoformat(known(item.trip[direction])))}" if moved else
                  f" en lugar de las {old.leaves:%H:%M}" if old else "")
        parts.append(f"{'Salir' if direction == 'out' else 'Volver'} el {day_text(train.leaves.date())}"
                     + ("" if moved else f" a las {train.leaves:%H:%M}") + before + f" ({train_text(train)}).")
    return " ".join(parts)


def difference_text(item: flexible.TripOptions, option: flexible.Option) -> str:
    if not item.current:
        return ""
    new, old = option.choice, item.current.choice
    parts = []
    if minutes := new.minutes - old.minutes:
        parts.append(f"{hours(abs(minutes))} {'más' if minutes > 0 else 'menos'} de tren")
    for count, word in ((new.changes - old.changes, "transbordo"), (new.payments - old.payments, "pago")):
        if count:
            parts.append(f"{abs(count)} {word}{'s' * (abs(count) != 1)} {'más' if count > 0 else 'menos'}")
    return f" Cambia: {', '.join(parts)}." if parts else ""


def flexible_flags(plan: Plan, margin: int, operators: list[str]) -> str:
    saved = plan.get("flexible", {})
    return ((f" --flexible {margin}" if margin != saved.get("days", 1) else "")
            + (f" --operadores {','.join(operators)}" if set(operators) != set(saved.get("operators", plan["operators"])) else ""))


def change_command(plan: Plan, item: flexible.TripOptions, option: flexible.Option, flags: str = "") -> str:
    ways: tuple[tuple[Direction, str], ...] = (("out", "--ida"), ("back", "--vuelta"))
    dates = "".join(f" {flag} {option.trip[d]}" for d, flag in ways if option.trip[d] != item.trip[d])
    return f"trenes cambios {plan['name']} --viaje {item.trip['n']}{dates}{flags} --aplicar"


def option_data(item: flexible.TripOptions, option: flexible.Option) -> dict:
    choice, old = option.choice, item.current.choice if item.current else None
    return {"trip": option.n, "out": option.trip["out"], "back": option.trip["back"], "trains": choice.trains,
            "total_cents": choice.total_cents, "saving_cents": item.saving(option), "estimated": choice.estimated,
            "moved_days": option.moved, "minutes": choice.minutes, "changes": choice.changes, "payments": choice.payments,
            "minutes_difference": choice.minutes - old.minutes if old else None,
            "changes_difference": choice.changes - old.changes if old else None,
            "payments_difference": choice.payments - old.payments if old else None}


def changes_data(explored: list[flexible.TripOptions], failed: list[str], best: flexible.Combination) -> dict:
    items = {x.trip["n"]: x for x in explored}
    return {"trips": [{"n": x.trip["n"], "current_cents": x.current.total_cents if x.current else None,
                       "suggestions": [option_data(x, o) for o in x.suggestions()],
                       "options": [option_data(x, o) for o in x.by_days()]} for x in explored],
            "combination": {"changes": [option_data(items[o.n], o) for o in best.options], "total_cents": best.total_cents,
                            "saving_cents": best.saving_cents, "complete": best.complete,
                            "budget_cents": best.budget_cents,
                            "fits": best.fits if best.complete or not best.fits else None},
            "failed": failed}


def print_suggestions(plan: Plan, explored: list[flexible.TripOptions], best: flexible.Combination,
                      flags: str = "") -> None:
    found = [(x, o) for x in explored for o in x.suggestions()]
    if not found and not best.options:
        out.print("No hay cambios que merezcan la pena.")
    shown = {x.trip["n"] for x, _ in found}
    small = [(saved, item.trip["n"]) for item in explored if item.current and item.trip["n"] not in shown
             for o in item.by_days() if (saved := known(item.saving(o))) > 0]
    if small:
        saving, number = max(small, key=lambda x: (x[0], -x[1]))
        out.print(f"Hay cambios que ahorran menos, hasta {euros(saving)} en el viaje {number}. "
                  f"Míralos con `trenes cambios {plan['name']} --viaje {number}{flags}`.")
    for item, option in found:
        price = euros(option.total_cents, option.choice.estimated)
        head = (f"ahorra {euros(item.saving(option), option.choice.estimated or item.current.choice.estimated)}"
                if item.current else f"hay trenes por {price}")
        out.print(f"[bold]Viaje {option.n}: {head}.[/bold] {option_text(item, option)}{difference_text(item, option)}")
        out.print(f"  {change_command(plan, item, option, flags)}", soft_wrap=True)
    if best.options:
        trips = ", ".join(str(n) for n in sorted(o.n for o in best.options))
        gain = f" Ahorras {euros(best.saving_cents)}." if best.saving_cents > 0 else ""
        budget = f" --presupuesto {best.budget_cents / 100:g}" if best.budget_cents is not None else ""
        out.print(f"Mejor combinación: cambia {'el viaje' if len(best.options) == 1 else 'los viajes'} {trips}. "
                  f"{'Total' if best.complete else 'Subtotal'} {euros(best.total_cents)}.{gain}")
        out.print(f"  trenes cambios {plan['name']}{budget}{flags} --aplicar", soft_wrap=True)
    if best.budget_cents is not None:
        if not best.fits:
            out.print(f"[red]No cabe en {euros(best.budget_cents)}.[/red] "
                      f"Faltan {euros(best.total_cents - best.budget_cents)}.")
        elif best.complete:
            out.print(f"Cabe en {euros(best.budget_cents)}. Quedan {euros(best.budget_cents - best.total_cents)}.")
        else:
            out.print("Faltan precios. Todavía no se sabe si el plan completo cabe.")


def print_options(plan: Plan, item: flexible.TripOptions, flags: str = "") -> None:
    table = Table("Ida", "", *(["Vuelta", ""] if item.trip["back"] else []), box=box.SIMPLE_HEAD, pad_edge=False,
                  padding=(0, 1, 0, 0))
    table.add_column("Total", justify="right", no_wrap=True)
    table.add_column("Diferencia", justify="right", no_wrap=True)
    for option in [*([item.current] if item.current else []), *item.by_days()]:
        row = []
        for direction in planner.directions(option.trip):
            key = option.choice.trains.get(direction)
            row += [day_text(date.fromisoformat(known(option.trip[direction]))),
                    train_text(known(planner.train_of(option.trip, direction, key))) if key else "comprado"]
        saving = item.saving(option)
        colour = "green" if saving and saving > 0 else "red"
        row += [euros(option.total_cents, option.choice.estimated),
                "actual" if option is item.current else "" if saving is None else "igual" if not saving else
                f"[{colour}]{'-' if saving > 0 else '+'}{euros(abs(saving))}[/]"]
        table.add_row(*row, style="bold" if option is item.current else None)
    out.print(f"[bold]Viaje {item.trip['n']}[/bold]")
    out.print(table)
    out.print(f"Elige una con `trenes cambios {plan['name']} --viaje {item.trip['n']} --ida FECHA"
              f"{' --vuelta FECHA' if item.trip['back'] else ''}{flags} --aplicar`.")


def print_failed(failed: list[str]) -> None:
    for text in failed:
        out.print(f"[yellow]Sin respuesta: {escape(text)}[/yellow]")


def print_iryo_gap(explored: list[flexible.TripOptions]) -> None:
    if any(planner.iryo_missing(o.trip, d)
           for x in explored for o in x.options if o.moved for d in planner.free_directions(o.trip)):
        out.print("Faltan precios de Iryo en algunas fechas. Cópialos con `trenes precios ORIGEN DESTINO --mes MES --iryo`.")


Flexible = Annotated[Optional[int], typer.Option("--flexible", min=0, max=flexible.MAX_DAYS,
                                                 help="Días antes o después de cada fecha.")]


def find_trips(origin: Origin, destination: Destination,
               outbound: Annotated[Optional[str], typer.Option("--ida", "--out", help="viernes@tarde")] = None,
               inbound: Annotated[Optional[str], typer.Option("--vuelta", "--back", help="domingo@noche")] = None,
               month: Annotated[Optional[str], typer.Option("--mes", "--month", help="febrero o 2027-02")] = None,
               start: Annotated[Optional[str], typer.Option("--desde", "--from", help="Primera fecha, en lugar de --mes.")] = None,
               end: Annotated[Optional[str], typer.Option("--hasta", "--to", help="Última fecha, en lugar de --mes.")] = None,
               margin: Flexible = 1,
               budget: Annotated[Optional[float], typer.Option("--presupuesto", min=0,
                                                               help="Euros para todo el plan y todos los viajeros.")] = None,
               people: For = None, adults: Adults = None, cards: Discounts = None,
               max_price: Annotated[Optional[float], typer.Option("--max", "--max-price", min=1,
                                                                  help="Euros por persona y trayecto, con descuento.")] = None,
               prefer: Annotated[str, typer.Option("--prefiere", "--prefer",
                                                   help="mejor, precio, rapido, primero o ultimo")] = "mejor",
               arrive: Annotated[Optional[str], typer.Option("--llega-antes", "--arrive-by",
                                                             help="Última llegada, HH:MM, en cada trayecto.")] = None,
               direct: Direct = False,
               operators: Operators = None,
               name: Annotated[Optional[str], typer.Option("--nombre", "--name", help="Nombre del plan.")] = None,
               replace: Annotated[bool, typer.Option("--reemplazar", "--replace", help="Cambia un plan que ya existe.")] = False,
               fresh: Fresh = False, as_json: Json = False, children: Children = None,
               babies: Babies = None) -> None:
    """Crea un plan y busca fechas cercanas más baratas."""
    margin = 1 if margin is None else margin
    doc = create_plan(origin, destination, outbound, inbound, month, start, end, people, adults, cards, max_price, prefer,
                      arrive, direct, operators, name, replace, fresh, False,
                      children=children, babies=babies, flexible={"days": margin, "operators": operator_list(operators)})
    explored, failed = flexible.explore(doc, margin, doc["operators"], progress, fresh)
    best = flexible.combine(doc, explored, None if budget is None else round(budget * 100))
    if as_json:
        return emit({"plan": doc, **changes_data(explored, failed, best)})
    show_plan(doc)
    print_failed(failed)
    print_iryo_gap(explored)
    print_suggestions(doc, explored, best)


def find_changes(name: PlanName, trip: OneTrip = None,
                 outbound: Annotated[Optional[str], typer.Option("--ida", "--out", help="Nueva fecha de ida.")] = None,
                 inbound: Annotated[Optional[str], typer.Option("--vuelta", "--back", help="Nueva fecha de vuelta.")] = None,
                 margin: Flexible = None,
                 budget: Annotated[Optional[float], typer.Option("--presupuesto", min=0,
                                                                 help="Euros para todo el plan y todos los viajeros.")] = None,
                 operators: Annotated[Optional[str], typer.Option("--operadores", "--operators",
                                                                  help="Para las fechas nuevas. Por defecto, los del plan.")] = None,
                 apply: Annotated[bool, typer.Option("--aplicar", help="Guarda el cambio en el plan.")] = False,
                 fresh: Fresh = False, as_json: Json = False) -> None:
    """Busca fechas cercanas más baratas para un plan."""
    found = look_for_changes(name, trip, outbound, inbound, margin, budget, operators, apply, fresh)
    doc, live, explored, failed, best = found.plan, found.live, found.explored, found.failed, found.best
    names, margin = found.names, found.margin
    if as_json:
        return emit(found.to_dict(apply))
    print_failed(failed)
    if apply:
        show_plan(doc)
        return
    for entry in live["trips"]:
        for note in planner.gaps(entry) if not entry["skip"] else []:
            if "sin consultar" not in note:
                out.print(f"[yellow]Viaje {entry['n']}: {escape(note)}[/yellow]")
    print_iryo_gap(explored)
    flags = flexible_flags(doc, margin, names)
    if trip:
        return print_options(live, next(x for x in explored if x.trip["n"] == trip), flags)
    print_suggestions(live, explored, best, flags)


@dataclass
class Changes:
    plan: Plan
    live: Plan
    explored: list[flexible.TripOptions]
    failed: list[str]
    best: flexible.Combination
    names: list[str]
    margin: int

    def to_dict(self, applied: bool) -> dict[str, Any]:
        return {"applied": applied, **({"plan": self.plan} if applied else {}),
                **changes_data(self.explored, self.failed, self.best)}


def look_for_changes(name: str, trip: int | None, outbound: str | None, inbound: str | None, margin: int | None,
                     budget: float | None, operators: str | None, apply: bool, fresh: bool) -> Changes:
    if (outbound or inbound) and not (trip and apply):
        raise UsageError("--ida y --vuelta se usan con --viaje y --aplicar.")
    if trip and budget is not None:
        raise UsageError("--presupuesto es para todo el plan. No se usa con --viaje.")
    with store.lock():
        doc = store.load_plan(name)
        if trip and planner.trip_number(doc, trip)["skip"]:
            raise UsageError(f"El viaje {trip} está saltado.")
        names = flexible_operators(doc, operators)
        live = copy.deepcopy(doc)
        planner.refresh(live, [t for t in live["trips"] if not t["skip"]], progress, fresh)
        if discounts.cards_of(live) != discounts.cards_of(doc):
            raise UsageError(f"Ha cambiado el descuento de un viajero. Ejecuta `trenes actualizar {doc['name']}`.")
        margin = doc.get("flexible", {}).get("days", 1) if margin is None else margin
        explored, failed = flexible.explore(live, margin, names, progress, fresh)
        best = flexible.combine(live, explored, None if budget is None else round(budget * 100))
        if apply:
            options = best.options
            if trip:
                item = next(x for x in explored if x.trip["n"] == trip)
                options = [flexible.find(item, parse_day(outbound) if outbound else None,
                                         parse_day(inbound) if inbound else None)]
            elif not best.complete or not best.fits:
                raise UsageError("La combinación no cubre todos los viajes o no cabe en el presupuesto. "
                                 "Aplica los cambios uno a uno con --viaje.")
            flexible.apply(doc, options)
            planner.save(doc)
            remember(doc)
    return Changes(doc, live, explored, failed, best, names, margin)
