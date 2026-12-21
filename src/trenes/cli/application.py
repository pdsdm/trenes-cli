import json
import sys
from collections.abc import Callable
from typing import Annotated, Optional

import typer
from rich.markup import escape

from trenes import __version__
from trenes.core.errors import TrenesError, UsageError
from trenes.storage import store

from . import (
    alerts,
    alternatives,
    booking,
    budget,
    common,
    fares,
    iryo,
    plans,
    profiles,
    reports,
    search,
)
from .common import err

app = typer.Typer(invoke_without_command=True, add_completion=False, rich_markup_mode=None, pretty_exceptions_enable=False,
                  help="Busca, planifica y compra trenes en España: Renfe, Ouigo e Iryo.")
people_app = typer.Typer(no_args_is_help=True, help="Viajeros guardados en este ordenador.")
app.add_typer(people_app, name="personas")
app.add_typer(people_app, name="people", hidden=True)
profiles_app = typer.Typer(no_args_is_help=True, help="Viajes que se repiten cada mes.")
app.add_typer(profiles_app, name="perfiles")
app.add_typer(profiles_app, name="profiles", hidden=True)


def command(name: str, function: Callable, *aliases: str, group: typer.Typer = app) -> None:
    group.command(name)(function)
    for alias in aliases:
        group.command(alias, hidden=True)(function)


@app.callback()
def start(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand:
        return
    if sys.stdin.isatty() and sys.stdout.isatty():
        return interface()
    print(ctx.get_help())
    raise typer.Exit(2)


def interface(name: Annotated[Optional[str], typer.Argument(metavar="[PLAN]")] = None) -> None:
    """Abre los planes en una pantalla interactiva."""
    from trenes import tui

    common.need_terminal("interfaz")
    to_buy = tui.run(store.load_plan(name)["name"] if name else None)
    if to_buy:
        app(["comprar", to_buy], standalone_mode=False)


def mcp_server() -> None:
    """Inicia el servidor MCP por stdio para agentes."""
    try:
        from trenes import mcp_server as server
    except ModuleNotFoundError as error:
        if not (error.name or "").startswith("mcp"):
            raise
        raise UsageError("Falta el paquete mcp. Instálalo con `uv tool install --with mcp .` "
                         "o `uv sync --extra mcp`.") from None
    server.serve()


def web_server(port: Annotated[int, typer.Option("--puerto", "--port", min=0, max=65535,
                                                  help="Puerto local. 0 elige uno libre.")] = 8765) -> None:
    """Revisa los planes en el navegador, solo desde este ordenador."""
    from trenes import web

    web.serve(port)


def version() -> None:
    """Escribe la versión."""
    print(__version__)


command("estaciones", search.stations, "stations")
command("buscar", search.search, "search")
command("precios", search.month_view, "prices")
command("plan", plans.plan)
command("planes", plans.plans, "plans")
command("ver", plans.show, "show")
command("editar", plans.edit, "edit")
command("actualizar", plans.refresh, "refresh")
command("iryo", iryo.iryo)
command("comprar", booking.buy, "buy")
command("tarifas", fares.show_fares, "fares")
command("marcar", booking.mark, "mark")
command("añadir", profiles.people_add, "add", "anadir", group=people_app)
command("completar", profiles.people_complete, "complete", group=people_app)
command("lista", profiles.people_list, "list", group=people_app)
command("quitar", profiles.people_remove, "remove", group=people_app)
command("guardar", profiles.profile_save, "save", group=profiles_app)
command("lista", profiles.profile_list, "list", group=profiles_app)
command("quitar", profiles.profile_remove, "remove", group=profiles_app)
command("usar", profiles.profile_use, "use", group=profiles_app)
command("optimizar", budget.optimise)
command("comparar", budget.compare)
command("encontrar", alternatives.find_trips, "find")
command("cambios", alternatives.find_changes, "alternatives")
command("historial", reports.price_history)
command("aconsejar", reports.give_advice, "advise")
command("vigilar", alerts.watch_prices)
command("calendario", plans.calendar_file)
command("interfaz", interface)
command("mcp", mcp_server, "server")
command("web", web_server)
command("version", version)


def main() -> None:
    try:
        app()
    except TrenesError as error:
        if "--json" in sys.argv:
            print(json.dumps({"error": error.to_dict()}, ensure_ascii=False), file=sys.stderr)
        else:
            err.print(f"[red]Error:[/red] {escape(error.message)}")
        sys.exit(error.exit_code)
