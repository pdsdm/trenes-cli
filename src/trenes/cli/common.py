import json
import sys
from collections.abc import Callable
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.markup import escape

from trenes.core import discounts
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


def party(people: str | None, adults: int | None, cards: str | None) -> tuple[list[str], list[str | None]]:
    ids = store.pick_people(people)
    if ids and adults is not None:
        raise UsageError("Usa --para o --adultos, no los dos.")
    if ids and cards is not None:
        raise UsageError("Cada persona guardada tiene su descuento. Cámbialo con `trenes personas añadir`.")
    if ids:
        saved = store.people()
        found = [saved[p].get("card") for p in ids]
    else:
        found = discounts.parse_list(cards, adults)[1]
    if len(found) > 9:
        raise UsageError("Una compra admite 9 viajeros como máximo.")
    return ids, found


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
