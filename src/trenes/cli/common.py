import json
import sys
from collections.abc import Callable, Sequence
from datetime import date
from typing import Annotated, NamedTuple, Optional

import typer
from rich.console import Console
from rich.markup import escape

from trenes.core import discounts, schedule
from trenes.core import people as people_rules
from trenes.core.errors import TrenesError, UsageError
from trenes.core.models import OPERATORS
from trenes.core.plans import Plan
from trenes.core.stations import normalise, resolve
from trenes.storage import history, store

out = Console(highlight=False)
err = Console(stderr=True, highlight=False)

Json = Annotated[bool, typer.Option("--json", help="Escribe JSON.")]
For = Annotated[Optional[str], typer.Option("--para", "--for", help="Personas guardadas, separadas por comas.")]
Adults = Annotated[Optional[int], typer.Option("--adultos", "--adults", min=1, max=9, help="Número de adultos.")]
Children = Annotated[Optional[int], typer.Option("--ninos", "--children", min=0, max=8, help="Número de niños de 4 a 13 años.")]
Babies = Annotated[Optional[int], typer.Option("--bebes", "--babies", min=0, max=4, help="Número de bebés de 0 a 3 años.")]
Discounts = Annotated[Optional[str], typer.Option(
    "--descuento", "--discount", help="familia-general, familia-especial, dorada o estudiante. Uno para todos, o uno por "
    "persona con comas (ninguno para quien no tiene).")]
Direct = Annotated[bool, typer.Option("--directo", "--direct", help="Solo trenes sin transbordo.")]
Operators = Annotated[Optional[str], typer.Option("--operadores", "--operators", help="renfe,ouigo,iryo")]
Fresh = Annotated[bool, typer.Option("--actualizar", "--fresh", help="Consulta otra vez, sin usar los precios "
                                     "guardados: 15 minutos, o 12 horas en Iryo.")]
CopyIryo = Annotated[bool, typer.Option("--iryo", help="Abre las páginas de Iryo para que las copies.")]
Complete = Annotated[bool, typer.Option("--completo", "--complete", help="Espera y sigue hasta tener todos los precios "
                                        "de Iryo. Un mes tarda alrededor de 1 hora.")]
Times = Annotated[bool, typer.Option("--tiempos", "--timing", help="Muestra el número de consultas y lo que tardan.")]
Origin = Annotated[str, typer.Argument(metavar="ORIGEN")]
Destination = Annotated[str, typer.Argument(metavar="DESTINO")]
PlanName = Annotated[str, typer.Argument(metavar="PLAN")]
TripNumber = Annotated[int, typer.Option("--viaje", "--trip", min=1, help="Número del viaje.")]
OneTrip = Annotated[Optional[int], typer.Option("--viaje", "--trip", min=1, help="Solo este viaje.")]


def confirm(question: str) -> bool:
    while True:
        answer = normalise(typer.prompt(f"{question} [s/n]", default="n", show_default=False))
        if answer in ("s", "si", "y", "yes"):
            return True
        if answer in ("n", "no"):
            return False


def emit(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


class Party(NamedTuple):
    ids: list[str]
    cards: list[str | None]
    children: int
    babies: int
    kids: list[str]


def party(people: str | None, adults: int | None, cards: str | None, children: int | None = None,
          babies: int | None = None, days: Sequence[date] = ()) -> Party:
    ids = store.pick_people(people)
    if ids and adults is not None:
        raise UsageError("Usa --para o --adultos, no los dos.")
    if ids and (children is not None or babies is not None):
        raise UsageError("Usa --para, o --ninos y --bebes. Con --para, la edad sale de la fecha de nacimiento.")
    if ids and cards is not None:
        raise UsageError("Cada persona guardada tiene su descuento. Cámbialo con `trenes personas añadir`.")
    kids: list[str] = []
    if ids:
        saved = store.people()
        groups = {p: {people_rules.group(saved[p], day) for day in days or [schedule.today()]} for p in ids}
        for who, found in groups.items():
            if len(found) > 1:
                raise UsageError(f"{who} cambia de grupo de edad entre esas fechas. Usa un periodo más corto.")
        first = {p: next(iter(g)) for p, g in groups.items()}
        kids = [p for p in ids if first[p] != "adult"]
        adult_ids = [p for p in ids if first[p] == "adult"]
        if not adult_ids:
            raise UsageError("Hace falta al menos un adulto.")
        found_cards = [saved[p].get("card") for p in adult_ids]
        count = (sum(first[p] == "child" for p in ids), sum(first[p] == "baby" for p in ids))
        ids = adult_ids
    else:
        found_cards = discounts.parse_list(cards, adults)[1]
        count = (children or 0, babies or 0)
    if len(found_cards) + sum(count) > 9:
        raise UsageError("Una compra admite 9 viajeros como máximo.")
    return Party(ids, found_cards, count[0], count[1], kids)


def route(origin: str, destination: str):
    a, b = resolve(origin), resolve(destination)
    if a == b:
        raise UsageError("El origen y el destino son iguales.")
    return a, b


def operator_list(text: str | None) -> list[str]:
    if not text:
        return list(OPERATORS)
    chosen = [o.strip().lower() for o in text.split(",") if o.strip()]
    if not chosen or any(o not in OPERATORS for o in chosen):
        raise UsageError(f"Los operadores son {', '.join(OPERATORS)}.")
    return chosen


def progress(text: str) -> None:
    if err.is_terminal:
        err.print(f"[dim]consultado {text}[/dim]")


def need_terminal(command: str) -> None:
    if not sys.stdin.isatty():
        raise UsageError(f"`trenes {command}` necesita una terminal, porque hace preguntas.")


def remember(plan: Plan) -> None:
    save_history(lambda: history.record_plan(plan))


def save_history(save: Callable[[], int]) -> None:
    try:
        save()
    except TrenesError as error:
        err.print(f"[yellow]No he guardado el historial: {escape(error.message)}[/yellow]")
