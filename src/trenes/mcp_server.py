import contextlib
import io
import json
from collections.abc import Callable
from typing import Any

import typer
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from trenes.cli import (
    alerts,
    alternatives,
    booking,
    budget,
    fares,
    plans,
    profiles,
    reports,
    search,
)
from trenes.cli.common import operator_list, party, route
from trenes.core import discounts, people
from trenes.core.errors import TrenesError, UsageError
from trenes.core.models import known
from trenes.core.plans import Plan
from trenes.core.schedule import Rule, expand, month_range, parse_day, today
from trenes.monitoring import scheduler
from trenes.planning import planner
from trenes.storage import profiles as saved_profiles
from trenes.storage import store

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True)
LOCAL_READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                                  open_world_hint=False)
CHANGES = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True)
REFRESHES = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True)
SETS = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

INSTRUCTIONS = (
    "Search, plan and prepare train trips in Spain: Renfe, Ouigo and Iryo. Amounts are in cents and cover all "
    "travellers. Tools that change state return only a preview until confirm is true. Ask the user before you set "
    "confirm to true. The purchase tool never opens a browser: the user runs the command it returns."
)

server = MCPServer("trenes", instructions=INSTRUCTIONS)


def run(function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    buffer = io.StringIO()
    try:
        with contextlib.redirect_stdout(buffer):
            function(*args, **kwargs)
    except typer.Exit:
        pass
    except TrenesError as error:
        raise ToolError(json.dumps({"error": error.to_dict()}, ensure_ascii=False)) from error
    text = buffer.getvalue()
    try:
        return json.loads(text)
    except ValueError:
        return {"text": text.strip()}


def failure(error: TrenesError) -> ToolError:
    return ToolError(json.dumps({"error": error.to_dict()}, ensure_ascii=False))


def preview(action: str, arguments: dict, **details: Any) -> dict:
    return {"preview": True, "applied": False, "action": action, "arguments": arguments, **details,
            "next": "Show this to the user. Call again with confirm=true to apply it."}


def given(**values: Any) -> dict:
    return {k: v for k, v in values.items() if v not in (None, False)}


@server.tool(annotations=LOCAL_READ_ONLY)
def search_stations(query: str) -> Any:
    """Find stations by name or code."""
    return run(search.stations, query, True)


@server.tool(annotations=READ_ONLY)
def search_trains(origin: str, destination: str, day: str, back: str | None = None, after: str = "00:00",
                  before: str = "23:59", people: str | None = None, adults: int | None = None,
                  cards: str | None = None, operators: str | None = None, sort: str = "time", direct: bool = False,
                  everything: bool = False, fresh: bool = False, children: int | None = None,
                  babies: int | None = None) -> Any:
    """Search trains for a day, or for an outbound and a return day. Day: 2027-02-05, 5/2, friday, today.
    Children are 4 to 13 years old (0 to 8) and babies 0 to 3 years old (0 to 4). They do not combine with people."""
    return run(search.search, origin, destination, day, back, after, before, people, adults, cards, operators, sort,
               direct, everything, None, False, fresh, False, True, children=children, babies=babies)


@server.tool(annotations=LOCAL_READ_ONLY)
def list_plans() -> Any:
    """List the names of the saved plans."""
    return run(plans.plans, True)


@server.tool(annotations=LOCAL_READ_ONLY)
def show_plan(name: str, trip: int | None = None) -> Any:
    """Show a saved plan, or all trains of one trip."""
    return run(plans.show, name, trip, True)


@server.tool(annotations=READ_ONLY)
def monthly_prices(origin: str, destination: str, month: str, weekdays: str | None = None, window: str = "cualquiera",
                   both: bool = False, people: str | None = None, adults: int | None = None, cards: str | None = None,
                   direct: bool = False, operators: str | None = None, fresh: bool = False,
                   children: int | None = None, babies: int | None = None) -> Any:
    """Lowest price of each day of a month. Month: february or 2027-02. Window: 16:00-21:00, tarde, noche.
    Children are 4 to 13 years old (0 to 8) and babies 0 to 3 years old (0 to 4). They do not combine with people."""
    return run(search.month_view, origin, destination, month, weekdays, window, both, False, people, adults, cards,
               direct, operators, False, False, fresh, False, True, children=children, babies=babies)


@server.tool(annotations=LOCAL_READ_ONLY)
def compare_options(name: str) -> Any:
    """Compare the combinations of trains of a plan, from the cheapest to the most comfortable."""
    return run(budget.compare, name, True)


@server.tool(annotations=LOCAL_READ_ONLY)
def check_budget(name: str, budget_euros: float) -> Any:
    """Check if a plan fits a budget in euros for all trips and travellers. Saves nothing."""
    return run(budget.optimise, name, budget_euros, False, False, True)


@server.tool(annotations=READ_ONLY)
def flexible_alternatives(name: str, trip: int | None = None, margin: int | None = None,
                          budget_euros: float | None = None, operators: str | None = None, fresh: bool = False) -> Any:
    """Look for cheaper dates close to the dates of a plan. Saves nothing."""
    return run(alternatives.find_changes, name, trip, None, None, margin, budget_euros, operators, False, fresh, True)


@server.tool(annotations=LOCAL_READ_ONLY)
def purchase_advice(name: str, trip: int | None = None) -> Any:
    """Compare the prices of a plan with the prices saved before. It does not predict future prices."""
    return run(reports.give_advice, name, trip, True)


@server.tool(name="fares", annotations=READ_ONLY)
def trip_fares(name: str, trip: int, extras: str | None = None) -> Any:
    """Compare the fares of a trip with the extras you need, for example maleta:2,asiento."""
    return run(fares.show_fares, name, trip, extras)


@server.tool(annotations=CHANGES)
def create_plan(origin: str, destination: str, outbound: str, inbound: str | None = None, month: str | None = None,
                start: str | None = None, end: str | None = None, people: str | None = None,
                adults: int | None = None, cards: str | None = None, max_price: float | None = None,
                prefer: str = "mejor", arrive_by: str | None = None, direct: bool = False,
                operators: str | None = None, name: str | None = None, replace: bool = False,
                confirm: bool = False, children: int | None = None, babies: int | None = None) -> Any:
    """Create a plan for many dates, for example outbound viernes@tarde and inbound domingo@noche. It writes a
    file. With replace it overwrites a plan of the same name. Without confirm it returns a preview.
    Children are 4 to 13 years old (0 to 8) and babies 0 to 3 years old (0 to 4). They do not combine with people."""
    arguments = given(origin=origin, destination=destination, outbound=outbound, inbound=inbound, month=month,
                      start=start, end=end, people=people, adults=adults, cards=cards, max_price=max_price,
                      prefer=prefer, arrive_by=arrive_by, direct=direct, operators=operators, name=name,
                      replace=replace, children=children, babies=babies)
    if confirm:
        doc = run(plans.plan, origin, destination, outbound, inbound, month, start, end, people, adults, cards,
                  max_price, prefer, arrive_by, direct, operators, name, replace, False, False, False, True,
                  children=children, babies=babies)
        return {"preview": False, "applied": True, "plan": doc}
    try:
        if bool(month) == bool(start and end):
            raise UsageError("Usa --mes, o --desde y --hasta juntos.")
        a, b = route(origin, destination)
        first, last = month_range(month) if month else (parse_day(known(start)), parse_day(known(end)))
        days = expand(Rule.parse(outbound), Rule.parse(inbound) if inbound else None, first, last)
        party(people, adults, cards, children, babies, [d for pair in days for d in pair if d])
        operator_list(operators)
    except TrenesError as error:
        raise failure(error) from error
    return preview("create_plan", arguments, origin=a.to_dict(), destination=b.to_dict(),
                   trips=[{"out": day.isoformat(), "back": ret.isoformat() if ret else None} for day, ret in days],
                   existing_plan=store.existing_plan(name) if name else None)


def trip_summary(doc: Plan, trip: int) -> dict:
    item = planner.trip_number(doc, trip)
    return {"n": item["n"], "out": item["out"], "back": item["back"], "skip": item["skip"], "pins": item["pins"],
            "locked": planner.is_locked(item), "total_cents": planner.total(item)}


@server.tool(annotations=CHANGES)
def edit_plan(name: str, trip: int, skip: bool | None = None, outbound: str | None = None,
              inbound: str | None = None, no_limit: bool = False, confirm: bool = False) -> Any:
    """Skip or restore a trip, or pick another train, for example outbound renfe:18:27 or auto. It changes the saved
    plan. Without confirm it returns a preview."""
    arguments = given(name=name, trip=trip, skip=skip, outbound=outbound, inbound=inbound, no_limit=no_limit)
    if confirm:
        return {"preview": False, "applied": True,
                "plan": run(plans.edit, name, trip, skip, outbound, inbound, no_limit, True)}
    try:
        current = trip_summary(store.load_plan(name), trip)
    except TrenesError as error:
        raise failure(error) from error
    return preview("edit_plan", arguments, current=current)


@server.tool(annotations=SETS)
def set_alerts(name: str, every_hours: int = 6, target_euros: float | None = None, saving: str | None = None,
               lows: bool | None = None, flexible_days: int | None = None, stop: bool = False,
               confirm: bool = False) -> Any:
    """Check the prices of a plan every few hours and notify on this computer. Target and saving 0 remove the goal.
    Stop ends the checks. It installs a scheduled task. Without confirm it returns a preview."""
    arguments = given(name=name, every_hours=every_hours, target_euros=target_euros, saving=saving, lows=lows,
                      flexible_days=flexible_days, stop=stop)
    try:
        if not scheduler.MIN_HOURS <= every_hours <= scheduler.MAX_HOURS:
            raise UsageError(f"every_hours is between {scheduler.MIN_HOURS} and {scheduler.MAX_HOURS}.")
        options = alerts.watch_options(target_euros, saving, lows, flexible_days)
        doc = store.load_plan(name)
        if not confirm:
            return preview("set_alerts", arguments, options=options, current_goals=alerts.watch_goals(doc["name"]),
                           scheduled=any(i.plan == doc["name"] for i in scheduler.scheduled()))
    except TrenesError as error:
        raise failure(error) from error
    result = run(alerts.watch_prices, name, every_hours, target_euros, saving, lows, flexible_days, stop, False)
    return {"preview": False, "applied": True, **result}


@server.tool(annotations=SETS)
def start_purchase(name: str, trip: int | None = None, confirm: bool = False) -> Any:
    """Prepare the purchase of the pending trips of a plan. It opens nothing. With confirm it returns the
    `trenes comprar` command that the user runs in a terminal. The user pays on the web of the operator."""
    try:
        doc = store.load_plan(name)
        items = [planner.trip_number(doc, trip)] if trip else [t for t in doc["trips"] if not t["skip"]]
    except TrenesError as error:
        raise failure(error) from error
    pending = [{"trip": t["n"], "operator": b["operator"], "state": b["state"], "total_cents": b["total_cents"]}
               for t in items for b in t["bookings"] if b["state"] in ("planned", "failed")]
    stuck = [t["n"] for t in items for b in t["bookings"] if b["state"] in ("opened", "unknown")]
    command = f"trenes comprar {doc['name']}" + (f" --viaje {trip}" if trip else "")
    arguments = given(name=name, trip=trip)
    details = {"pending": pending, "needs_result_first": stuck,
               "total_cents": sum(p["total_cents"] for p in pending)}
    if not confirm:
        return preview("start_purchase", arguments, **details)
    return {"preview": False, "applied": False, "command": command, **details,
            "note": "Nothing was opened. The user runs the command in a terminal and pays on the web of the operator."}


@server.tool(annotations=REFRESHES)
def refresh_plan(name: str, trip: int | None = None, operators: str | None = None) -> Any:
    """Look up new prices for the unpaid trips of a plan, or for one trip, and save them in the plan. It needs no
    confirm: it only updates prices and keeps paid trains and your choices of trains."""
    return run(plans.refresh, name, False, True, trip, operators)


@server.tool(annotations=LOCAL_READ_ONLY)
def price_history(name: str, trip: int | None = None) -> Any:
    """Show how the saved prices of the trains of a plan changed: first, previous, current and lowest price."""
    return run(reports.price_history, name, trip, True)


def booking_rows(doc: Plan, trip: int) -> list[dict]:
    item = planner.trip_number(doc, trip)
    return [{"operator": b["operator"], "legs": list(b["trains"]), "state": b["state"], "locator": b.get("locator"),
             "total_cents": b["total_cents"]} for b in item["bookings"]]


@server.tool(annotations=SETS)
def mark_booking(name: str, trip: int, state: str, locator: str | None = None, operator: str | None = None,
                 leg: str | None = None, confirm: bool = False) -> Any:
    """Record by hand the result of a purchase the user made: state paid, failed or unknown. Add the locator code
    when paid. With two purchases in a trip, give operator or leg (out or back). Without confirm it returns a
    preview."""
    arguments = given(name=name, trip=trip, state=state, locator=locator, operator=operator, leg=leg)
    if confirm:
        run(booking.mark, name, trip, state, operator, leg, locator)
        return {"preview": False, "applied": True, "trip": trip, "bookings": booking_rows(store.load_plan(name), trip)}
    try:
        if state not in booking.STATE_INPUT:
            raise UsageError("state is paid, failed or unknown.")
        current = booking_rows(store.load_plan(name), trip)
    except TrenesError as error:
        raise failure(error) from error
    return preview("mark_booking", arguments, current=current)


@server.tool(annotations=LOCAL_READ_ONLY)
def list_people() -> Any:
    """List the saved travellers. Document numbers are masked: only the last 3 characters show."""
    result = []
    for alias, data in store.people().items():
        card = discounts.CARDS.get(data.get("card") or "")
        result.append({"alias": alias, "name": data.get("name"), "surname": data.get("surname"),
                       "group": people.group(data, today()), "card": card.label if card else None,
                       "document_type": data.get("document_type") if data.get("document") else None,
                       "document": people.masked(data["document"]) if data.get("document") else None,
                       "missing": [f.label.split(" (")[0].lower() for f in people.missing(data)]})
    return result


@server.tool(annotations=LOCAL_READ_ONLY)
def list_profiles() -> Any:
    """List the saved profiles: reusable plan settings for a route."""
    return run(profiles.profile_list, True)


@server.tool(annotations=REFRESHES)
def use_profile(name: str, month: str | None = None, confirm: bool = False) -> Any:
    """Create the plan of another month with the settings of a profile. Month: february or 2027-02; by default the
    month after the last plan of the profile. It writes a file. Without confirm it returns a preview."""
    arguments = given(name=name, month=month)
    if confirm:
        doc = run(profiles.profile_use, name, month, None, False, False, True)
        return {"preview": False, "applied": True, "plan": doc}
    try:
        title, saved = saved_profiles.load(name)
        chosen = month or saved_profiles.next_month(saved_profiles.plans_of(title, saved))
        first = month_range(chosen)[0]
    except TrenesError as error:
        raise failure(error) from error
    plan_name = f"{title}-{first:%Y-%m}"
    return preview("use_profile", arguments, profile=saved, month=chosen, plan_name=plan_name,
                   existing_plan=store.existing_plan(plan_name))


@server.tool(annotations=SETS)
def export_calendar(name: str, all: bool = False) -> Any:
    """Write an .ics calendar file with the paid trains of a plan, or all trains with all. Returns the file path."""
    target = store.home() / f"{store.load_plan(name)['name']}.ics"
    run(plans.calendar_file, name, all, target)
    return {"path": str(target)}


def serve() -> None:
    server.run("stdio")
