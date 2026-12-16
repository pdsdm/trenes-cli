import json
import sys
import webbrowser
from datetime import date
from typing import Annotated, Optional

import typer
from rich import box
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from . import __version__, planner, purchase, store
from .errors import TrenesError, UsageError
from .models import OPERATORS, Train, adults_text, euros, useful
from .operators import iryo as iryo_shop
from .operators import ouigo as ouigo_shop
from .operators import renfe as renfe_shop
from .schedule import Rule, Window, expand, month_range, parse_day, parse_time
from .stations import find, normalise, resolve, short_name, title_name

app = typer.Typer(no_args_is_help=True, add_completion=False, rich_markup_mode=None, pretty_exceptions_enable=False,
                  help="Search, plan and buy trains in Spain: Renfe, Ouigo and Iryo.")
people_app = typer.Typer(no_args_is_help=True, help="Travellers stored on this computer.")
app.add_typer(people_app, name="people")
out = Console()
err = Console(stderr=True)

Json = Annotated[bool, typer.Option("--json", help="Print JSON.")]
For = Annotated[Optional[str], typer.Option("--for", help="People, separated by commas.")]
Adults = Annotated[Optional[int], typer.Option("--adults", min=1, max=9, help="Number of adults without names.")]
Direct = Annotated[bool, typer.Option("--direct", help="Only trains without changes.")]
Operators = Annotated[Optional[str], typer.Option("--operators", help="renfe,ouigo,iryo")]
COLOURS = {"renfe": "magenta", "ouigo": "cyan", "iryo": "red"}
STATE_COLOURS = {"paid": "green", "opened": "yellow", "unknown": "yellow", "failed": "red"}


def emit(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def party(people: str | None, adults: int | None) -> tuple[list[str], int]:
    ids = store.pick_people(people)
    if ids and adults is not None:
        raise UsageError("Use --for or --adults, not both.")
    if len(ids) > 9:
        raise UsageError("A booking can have 9 travellers maximum.")
    return ids, len(ids) or adults or 1


def operator_list(text: str | None) -> list[str]:
    if not text:
        return list(OPERATORS)
    chosen = [o.strip().lower() for o in text.split(",") if o.strip()]
    if not chosen or any(o not in OPERATORS for o in chosen):
        raise UsageError(f"Operators are {', '.join(OPERATORS)}.")
    return chosen


def progress(text: str) -> None:
    if err.is_terminal:
        err.print(f"[dim]checked {text}[/dim]")


def label(operator: str) -> str:
    return f"[{COLOURS[operator]}]{operator}[/]"


def kind_text(train: Train) -> str:
    kinds = dict.fromkeys(k.strip().upper().removeprefix("AVE ") for k in train.kind.split("+"))
    return f"[{COLOURS[train.operator]}]{escape('+'.join(kinds))}[/]"


def service_text(train: Train) -> str:
    return kind_text(train) + ("" if train.operator == "iryo" else f" {train.service}")


def duration(train: Train) -> str:
    return f"{train.minutes // 60}h{train.minutes % 60:02d}"


def changes_text(train: Train) -> str:
    return f"{train.changes} change{'s' * (train.changes > 1)}" if train.changes else "direct"


def train_text(train: Train) -> str:
    changes = f" {changes_text(train)}" if train.changes else ""
    return f"{train.leaves:%H:%M}-{train.arrives:%H:%M} {kind_text(train)}{changes}"


def train_table(trains: list[Train], title: str, chosen: str | None = None, sort: str = "time") -> Table:
    priced = [t for t in trains if t.cheapest]
    low = min((t.cheapest.total_cents for t in priced), default=None)
    quick = min((t.minutes for t in priced), default=None)
    ends = {"From": [short_name(t.origin) for t in trains], "To": [short_name(t.destination) for t in trains]}
    varying = [k for k, values in ends.items() if len(set(values)) > 1]
    fixed = [f"{k.lower()} {values[0]}" for k, values in ends.items()
             if k not in varying and values and normalise(values[0]) not in normalise(title)]
    table = Table("Departs", "Arrives", "Time", "", "Train", *varying, title=", ".join([title, *map(escape, fixed)]),
                  box=box.SIMPLE_HEAD, title_justify="left", title_style="bold",
                  pad_edge=False, padding=(0, 1, 0, 0))
    table.add_column("Price", justify="right", no_wrap=True)
    table.add_column("")
    for t in sorted(trains, key=lambda t: t.leaves if sort == "time" else
                    (t.cheapest is None, t.cheapest.total_cents if t.cheapest else 0, t.leaves)):
        marks = []
        if t.key == chosen:
            marks.append("[bold]selected[/bold]")
        if t.cheapest and t.cheapest.total_cents == low:
            marks.append("[green]cheapest[/green]")
        if t.cheapest and t.minutes == quick:
            marks.append("[blue]fastest[/blue]")
        names = {"From": short_name(t.origin), "To": short_name(t.destination)}
        table.add_row(f"{t.leaves:%H:%M}", f"{t.arrives:%H:%M}", duration(t), changes_text(t), service_text(t),
                      *(escape(names[k]) for k in varying),
                      euros(t.cheapest.total_cents) if t.cheapest else "[dim]not available[/dim]", ", ".join(marks),
                      style=None if t.cheapest else "dim")
    return table


@app.command()
def stations(query: str, as_json: Json = False) -> None:
    """Find a station or its code."""
    hits = find(query)
    if as_json:
        return emit([s.to_dict() for s in hits])
    if not hits:
        resolve(query)
    table = Table("Code", "Station", "Operators")
    for s in hits:
        table.add_row(s.code, escape(s.name), " ".join(label(o) for o in OPERATORS if s.code_for(o)))
    out.print(table)


@app.command()
def search(origin: str, destination: str,
           day: Annotated[str, typer.Option("--date", "-d", help="2027-02-05, 5/2, viernes, today or tomorrow.")],
           back: Annotated[Optional[str], typer.Option("--return", "-r", help="Return date.")] = None,
           after: Annotated[str, typer.Option(help="Earliest departure, HH:MM.")] = "00:00",
           before: Annotated[str, typer.Option(help="Latest departure, HH:MM.")] = "23:59",
           people: For = None, adults: Adults = None, operators: Operators = None,
           sort: Annotated[str, typer.Option(help="time or price")] = "time", direct: Direct = False,
           everything: Annotated[bool, typer.Option("--all", help="Also connections that another train beats.")] = False,
           open_page: Annotated[Optional[str], typer.Option("--open", help="Open the page of an operator.")] = None,
           as_json: Json = False) -> None:
    """Search one date, or one round trip."""
    a, b = resolve(origin), resolve(destination)
    first, last = parse_day(day), parse_day(back) if back else None
    if last and last < first:
        raise UsageError("The return date is before the outbound date.")
    _, count = party(people, adults)
    if sort not in ("time", "price"):
        raise UsageError("Sort is time or price.")
    if open_page and open_page not in OPERATORS:
        raise UsageError(f"Operators are {', '.join(OPERATORS)}.")
    window = Window(parse_time(after), parse_time(before))
    request = planner.Request(a, b, first, last, window, window, count)
    found = planner.search([request], operator_list(operators), progress)[0]
    if direct:
        for r in [r for results in found.values() for r in results]:
            r.trains = [t for t in r.trains if not t.changes]
    if as_json:
        emit({"origin": a.to_dict(), "destination": b.to_dict(), "adults": count,
              "out": [r.to_dict() for r in found["out"]], "back": [r.to_dict() for r in found["back"]]})
    for direction, when in (("out", first), ("back", last)):
        if as_json or not when:
            continue
        x, y = (a, b) if direction == "out" else (b, a)
        trains = [t for r in found[direction] for t in r.trains]
        shown = trains if everything else useful(trains)
        title = f"{escape(title_name(x.name))} → {escape(title_name(y.name))}, {when:%a %d %b %Y}, {adults_text(count)}"
        if shown:
            out.print(train_table(shown, title, sort=sort))
        else:
            out.print(f"[bold]{title}[/bold]: no trains.")
        if len(shown) < len(trains):
            out.print(f"[dim]Use --all to see {len(trains) - len(shown)} more: worse connections.[/dim]")
        for r in found[direction]:
            if r.status == "not_checked" and open_page != "iryo":
                out.print(f"{label('iryo')}: prices are only on its page. Add --open iryo to see it.")
            elif r.status not in ("ok", "not_served", "not_checked", "no_trains"):
                out.print(f"{label(r.operator)}: {escape(r.message or r.status)}")
            elif r.message and r.status != "not_served":
                out.print(f"[dim]{escape(r.message)}[/dim]")
    if open_page:
        open_search(open_page, a, b, first, last, count)
    results = [r for d in found.values() for r in d if r.status not in ("not_checked", "not_served")]
    if results and all(r.status not in ("ok", "no_trains") for r in results):
        raise typer.Exit(5)


def open_search(operator: str, a, b, day: date, back: date | None, adults: int) -> None:
    if not a.code_for(operator) or not b.code_for(operator):
        raise UsageError(f"{operator} does not serve this route.")
    if operator == "iryo":
        urls = [iryo_shop.link(a, b, day, adults)] + ([iryo_shop.link(b, a, back, adults)] if back else [])
    elif operator == "ouigo":
        urls = [ouigo_shop.link(a, b, day, back, [{}] * adults)]
    else:
        urls = [renfe_shop.link(a, b, day, back)[0]]
    for url in urls:
        webbrowser.open(url)


def show_plan(plan: dict) -> None:
    a, b = planner.stations(plan)
    who = ", ".join(plan["people"]) or adults_text(plan["adults"])
    limit = f", limit {euros(plan['max_price_cents'])} for one person and direction" if plan["max_price_cents"] else ""
    active = [t for t in plan["trips"] if not t["skip"]]
    with_state = any(bk["state"] != "planned" for t in active for bk in t["bookings"]) or len(active) < len(plan["trips"])
    round_trip = any(t["back"] for t in plan["trips"])
    out.print(f"[bold]{plan['name']}: {escape(title_name(a.name))} → {escape(title_name(b.name))}, {who}{limit}[/bold]")
    table = Table("#", "Out", "", "", *(["Back", "", ""] if round_trip else []), "Total",
                  *(["State"] if with_state else []), box=box.SIMPLE_HEAD, pad_edge=False, padding=(0, 1, 0, 0))
    for index in (1, 2, 4, 5) if round_trip else (1, 2):
        table.columns[index].no_wrap = index in (1, 4)
        table.columns[index].min_width = 9 if index in (1, 4) else 11
    for index in (3, 6, 7) if round_trip else (3, 4):
        table.columns[index].justify = "right"
        table.columns[index].no_wrap = True
    for trip in plan["trips"]:
        chosen = {d: planner.train_of(trip, d, key) for bk in trip["bookings"] for d, key in bk["trains"].items()}
        row = [str(trip["n"])]
        for d in ("out", "back") if round_trip else ("out",):
            train = chosen.get(d) or planner.best_single(plan, trip, d)
            why = None if train else planner.problem(plan, trip, d)
            day = date.fromisoformat(trip[d])
            row += [f"{day:%a} {day.day} {day:%b}", f"[red]{why}[/red]" if why else train_text(train),
                    euros(train.cheapest.total_cents) if train and train.cheapest else ""]
        row.append(euros(planner.total(trip)) if trip["bookings"] else "[red]no match[/red]")
        if with_state:
            parts = [f"[{STATE_COLOURS.get(bk['state'], 'white')}]{bk['state']}[/]"
                     + (f" {escape(bk['locator'])}" if bk["locator"] else "") for bk in trip["bookings"]]
            row.append("skipped" if trip["skip"] else ", ".join(dict.fromkeys(parts)))
        table.add_row(*row, style="dim" if trip["skip"] else None)
    out.print(table)
    amount = sum(planner.total(t) or 0 for t in active)
    payments = sum(len(t["bookings"]) for t in active)
    missing = sum(not t["bookings"] for t in active)
    out.print(f"Total {euros(amount)} for {adults_text(plan['adults'])}, in {payments} payment{'s' * (payments != 1)}."
              + (f" {missing} trip{'s' * (missing != 1)} without a match." if missing else ""))
    unchecked = [t for t in active if not planner.is_locked(t)
                 and any("iryo" in g and "not checked" in g for g in planner.gaps(t))]
    if unchecked:
        out.print(f"Iryo prices are not included. Add them with `trenes iryo {plan['name']}`.")
    for trip in active:
        for note in planner.gaps(trip):
            if "not checked" not in note:
                out.print(f"[yellow]Trip {trip['n']}: {escape(note)}[/yellow]")


@app.command()
def plan(origin: str, destination: str,
         outbound: Annotated[str, typer.Option("--out", help="fri@16:00-21:00 or viernes@tarde")],
         inbound: Annotated[Optional[str], typer.Option("--back", help="sun@18:00-23:30 or domingo@noche")] = None,
         month: Annotated[Optional[str], typer.Option(help="YYYY-MM")] = None,
         start: Annotated[Optional[str], typer.Option("--from", help="First date, in place of --month.")] = None,
         end: Annotated[Optional[str], typer.Option("--to", help="Last date, in place of --month.")] = None,
         people: For = None, adults: Adults = None,
         max_price: Annotated[Optional[float], typer.Option(min=1, help="Euros, one person, one direction.")] = None,
         prefer: Annotated[str, typer.Option(help="best, price, fastest, earliest or latest")] = "best",
         direct: Direct = False,
         operators: Operators = None, name: Annotated[Optional[str], typer.Option(help="Plan name.")] = None,
         replace: Annotated[bool, typer.Option("--replace", help="Replace a plan with the same name.")] = False,
         as_json: Json = False) -> None:
    """Plan the same trip for many dates."""
    if bool(month) == bool(start and end):
        raise UsageError("Use --month, or --from and --to together.")
    first, last = month_range(month) if month else (parse_day(start), parse_day(end))
    a, b = resolve(origin), resolve(destination)
    go, ret = Rule.parse(outbound), Rule.parse(inbound) if inbound else None
    days = expand(go, ret, first, last)
    if not days:
        raise UsageError("No date in this period matches the rule.")
    if len(days) > 31:
        raise UsageError("A plan can have 31 trips maximum. Use a shorter period.")
    ids, count = party(people, adults)
    title = store.check_name(name or f"{a.code}-{b.code}-{first:%Y-%m}".replace(" ", ""))
    with store.lock():
        if title in store.plan_names():
            if not replace:
                raise UsageError(f"The plan {title!r} exists. Use --replace or a different --name.")
            if any(planner.is_locked(t) for t in store.load_plan(title)["trips"]):
                raise UsageError(f"The plan {title!r} has open or paid bookings. Use a different --name.")
        doc = planner.new_plan(title, a, b, go, ret, days, ids, count, max_price, prefer, operator_list(operators),
                               direct)
        planner.refresh(doc, doc["trips"], progress)
        planner.save(doc)
    emit(doc) if as_json else show_plan(doc)


@app.command()
def plans(as_json: Json = False) -> None:
    """List the saved plans."""
    if as_json:
        return emit(store.plan_names())
    for item in store.plan_names():
        print(item)


@app.command()
def show(name: str, trip: Annotated[Optional[int], typer.Option(help="Show all trains of one trip.")] = None,
         as_json: Json = False) -> None:
    """Show a plan and the state of its bookings."""
    doc = store.load_plan(name)
    if as_json:
        return emit(planner.trip_number(doc, trip) if trip else doc)
    if not trip:
        return show_plan(doc)
    item = planner.trip_number(doc, trip)
    for direction in planner.directions(item):
        trains = useful([Train.from_dict(t) for t in item["trains"][direction]])
        chosen = next((bk["trains"][direction] for bk in item["bookings"] if direction in bk["trains"]), None)
        out.print(train_table(trains, f"Trip {trip} {direction}, {date.fromisoformat(item[direction]):%a %d %b %Y}", chosen))
    out.print(f"Change a train with `trenes edit {name} --trip {trip} --out renfe:18:27`.")


@app.command()
def edit(name: str, trip: Annotated[int, typer.Option(help="Trip number.")],
         skip: Annotated[Optional[bool], typer.Option("--skip/--keep", help="Remove or restore the trip.")] = None,
         outbound: Annotated[Optional[str], typer.Option("--out", help="renfe:18:27, or auto")] = None,
         inbound: Annotated[Optional[str], typer.Option("--back", help="ouigo:20:28, or auto")] = None,
         as_json: Json = False) -> None:
    """Skip a trip or select a different train."""
    with store.lock():
        doc = store.load_plan(name)
        item = planner.trip_number(doc, trip)
        if skip is not None:
            item["skip"] = skip
        for direction, service in (("out", outbound), ("back", inbound)):
            if service:
                if direction == "back" and not item["back"]:
                    raise UsageError("This trip has no return.")
                planner.pin(doc, item, direction, service)
        planner.choose(doc, item)
        planner.save(doc)
    emit(doc) if as_json else show_plan(doc)


@app.command()
def refresh(name: str, as_json: Json = False) -> None:
    """Search again for the trips that are not booked."""
    with store.lock():
        doc = store.load_plan(name)
        today = parse_day("today")
        trips = [t for t in doc["trips"] if not t["skip"] and not planner.is_locked(t) and parse_day(t["out"]) >= today]
        planner.refresh(doc, trips, progress)
        planner.save(doc)
    emit(doc) if as_json else show_plan(doc)


def need_terminal(command: str) -> None:
    if not sys.stdin.isatty():
        raise UsageError(f"`trenes {command}` needs a terminal, because you must answer questions.")


def ask_iryo_train(a, b, day: date, adults: int) -> list[Train]:
    trains = []
    while True:
        text = typer.prompt("Train as 16:30-19:15 45.50 (empty to finish)", default="", show_default=False).strip()
        if not text:
            return trains
        try:
            times, price = text.split()
            leaves, arrives = map(parse_time, times.split("-"))
            cents = round(float(price.replace(",", ".")) * 100)
            if not 0 < cents < 100000:
                raise ValueError
            trains.append(iryo_shop.make_train(a, b, day, leaves, arrives, cents, adults))
        except (ValueError, UsageError):
            err.print("Write the times, a space and the price for one person.")


@app.command()
def iryo(name: str, trip: Annotated[Optional[int], typer.Option(help="Only this trip.")] = None,
         only_above: Annotated[Optional[float], typer.Option(help="Only trips with a total above this price.")] = None,
         again: Annotated[bool, typer.Option("--again", help="Also trips that have Iryo prices.")] = False) -> None:
    """Add Iryo prices that you copy from its page."""
    need_terminal("iryo")
    with store.lock():
        doc = store.load_plan(name)
        if "iryo" not in doc["operators"]:
            raise UsageError("This plan does not include Iryo.")
        a, b = planner.stations(doc)
        items = [planner.trip_number(doc, trip)] if trip else doc["trips"]
        for item in items:
            amount = planner.total(item)
            if item["skip"] or planner.is_locked(item) or (
                    only_above is not None and amount is not None and amount <= only_above * 100):
                continue
            for direction in planner.directions(item):
                status = item["checks"][direction].get("iryo", {}).get("status")
                if status == "not_served" or (status != "not_checked" and not again):
                    continue
                x, y = (a, b) if direction == "out" else (b, a)
                day = parse_day(item[direction])
                url = iryo_shop.link(x, y, day)
                out.print(f"\nTrip {item['n']}: {escape(x.name)} → {escape(y.name)}, {day:%a %d %b %Y}")
                print(url)
                webbrowser.open(url)
                answer = typer.prompt("Copy the page for 1 adult, then press Enter. [m]anual, [s]kip, [q]uit",
                                      default="", show_default=False).strip().lower()
                if answer == "q":
                    show_plan(doc)
                    return
                if answer == "s":
                    continue
                trains = [] if answer == "m" else iryo_shop.parse_text(iryo_shop.read_clipboard(), x, y, day,
                                                                       doc["adults"])
                if answer != "m":
                    for t in trains:
                        out.print(f"  {t.leaves:%H:%M}-{t.arrives:%H:%M} "
                                  f"{euros(t.cheapest.total_cents // doc['adults'])} for one person")
                    if not trains:
                        out.print("The clipboard has no trains that the CLI can read.")
                    if not trains or not typer.confirm(f"Are these trains and prices correct for {day:%d %b}?"):
                        trains = []
                        answer = "m"
                if answer == "m":
                    trains = ask_iryo_train(x, y, day, doc["adults"])
                    if not trains:
                        continue
                planner.set_iryo(doc, item, direction, trains)
                planner.save(doc)
        show_plan(doc)


@app.command()
def buy(name: str, trip: Annotated[Optional[int], typer.Option(help="Only this trip.")] = None,
        yes: Annotated[bool, typer.Option("--yes", help="Approve the plan without a question.")] = False,
        no_wait: Annotated[bool, typer.Option("--no-wait", help="Open one booking, then exit.")] = False,
        dry_run: Annotated[bool, typer.Option("--dry-run", help="Print the links. Open nothing.")] = False) -> None:
    """Open each booking ready for you to pay."""
    if not dry_run and not (yes and no_wait):
        need_terminal("buy")
    with store.lock():
        doc = store.load_plan(name)
        items = [t for t in ([planner.trip_number(doc, trip)] if trip else doc["trips"]) if not t["skip"]]
        stuck = [t["n"] for t in items for bk in t["bookings"] if bk["state"] in ("opened", "unknown")]
        today = parse_day("today")
        work = [(t, bk) for t in items for bk in t["bookings"]
                if bk["state"] in ("planned", "failed") and parse_day(t["out"]) >= today]
        if dry_run:
            for item, booking in work:
                url, note = purchase.link(doc, item, booking, with_names=False)
                out.print(f"Trip {item['n']} {label(booking['operator'])} {euros(booking['total_cents'])}. {note}")
                print(url)
            return
        if stuck:
            err.print(f"Check these trips first: {', '.join(map(str, stuck))}. "
                      f"Use `trenes mark {name} --trip N --state paid|failed`.")
        if not work:
            raise UsageError("There are no bookings to open.")
        show_plan(doc)
        amount = sum(bk["total_cents"] for _, bk in work)
        if not yes and not typer.confirm(f"Open {len(work)} booking(s) for {euros(amount)}? You pay on each page"):
            return
        for item, booking in work:
            run_booking(doc, item, booking, no_wait)
            if no_wait:
                return
        show_plan(doc)


def run_booking(doc: dict, item: dict, booking: dict, no_wait: bool) -> None:
    title = f"Trip {item['n']}, {booking['operator']}"
    approved = booking["total_cents"]
    try:
        now = purchase.recheck(doc, item, booking)
    except UsageError as error:
        if no_wait:
            raise
        err.print(f"{title}: {escape(error.message)} This booking stays planned.")
        return
    limit = purchase.limit_cents(doc, item, booking)
    problem = None
    if now is None:
        problem = "the train is full or not available"
    elif limit is not None and now > limit:
        problem = f"the price is now {euros(now)}, above the limit"
    elif now > approved and (no_wait or not typer.confirm(
            f"{title}: the price changed from {euros(approved)} to {euros(now)}. Continue?")):
        problem = f"the price changed from {euros(approved)} to {euros(now)}"
    if problem:
        if no_wait:
            raise UsageError(f"{title}: {problem}. Run `trenes refresh {doc['name']}`.")
        err.print(f"{title}: {problem}. This booking stays planned. Run `trenes refresh {doc['name']}`.")
        return
    booking["total_cents"] = now
    url, note = purchase.link(doc, item, booking)
    purchase.set_state(doc, booking, "opened")
    out.print(f"\n[bold]{title}: {euros(now)}[/bold]")
    for direction, train in purchase.trains_of(item, booking).items():
        out.print(f"  {direction} {item[direction]} {train_text(train)} {train.service} {euros(train.cheapest.total_cents)}")
    out.print(note)
    if not webbrowser.open(url):
        purchase.set_state(doc, booking, "planned")
        raise UsageError("The browser did not open.")
    if no_wait:
        out.print(f"After payment, run `trenes mark {doc['name']} --trip {item['n']} --state paid`.")
        return
    answer = ""
    while answer not in ("p", "n", "u"):
        answer = typer.prompt("Result: [p]aid, [n]ot paid, [u]nknown").strip().lower()[:1]
    if answer == "p":
        locator = typer.prompt("Booking code", default="", show_default=False).strip()[:20]
        purchase.set_state(doc, booking, "paid", locator or None)
    else:
        purchase.set_state(doc, booking, "failed" if answer == "n" else "unknown")


@app.command()
def mark(name: str, trip: Annotated[int, typer.Option(help="Trip number.")],
         state: Annotated[str, typer.Option(help="paid, failed or unknown")],
         operator: Annotated[Optional[str], typer.Option(help="Needed when the trip has several bookings.")] = None,
         locator: Annotated[Optional[str], typer.Option(help="Booking code.")] = None) -> None:
    """Record the result of a booking by hand."""
    if state not in ("paid", "failed", "unknown"):
        raise UsageError("State is paid, failed or unknown.")
    with store.lock():
        doc = store.load_plan(name)
        item = planner.trip_number(doc, trip)
        hits = [bk for bk in item["bookings"] if operator in (None, bk["operator"])]
        opened = [bk for bk in hits if bk["state"] in ("opened", "unknown")]
        hits = opened[:1] if len(opened) == 1 else hits
        if len(hits) != 1:
            raise UsageError("Select one booking with --operator." if hits else "No booking matches.")
        purchase.set_state(doc, hits[0], state, locator)
        show_plan(doc)


@people_app.command("add")
def people_add(person: Annotated[str, typer.Argument(help="Short name, for example ana.")],
               name: Annotated[str, typer.Option(prompt="First name")],
               surname: Annotated[str, typer.Option(prompt="Surnames")]) -> None:
    """Add or change a traveller."""
    if not name.strip() or not surname.strip():
        raise UsageError("The first name and surnames are necessary.")
    data = store.people()
    data[store.check_name(person)] = {"name": name.strip(), "surname": surname.strip()}
    store.save_people(data)
    print(f"Saved {person}.")


@people_app.command("list")
def people_list() -> None:
    """List the travellers."""
    for person, data in store.people().items():
        print(f"{person}: {data['name']} {data['surname']}")


@people_app.command("remove")
def people_remove(person: str) -> None:
    """Remove a traveller."""
    data = store.people()
    if data.pop(person, None) is None:
        raise UsageError(f"There is no person {person!r}.")
    store.save_people(data)


@app.command()
def version() -> None:
    """Print the version."""
    print(__version__)


def main() -> None:
    try:
        app()
    except TrenesError as error:
        if "--json" in sys.argv:
            print(json.dumps({"error": error.to_dict()}, ensure_ascii=False), file=sys.stderr)
        else:
            err.print(f"[red]Error:[/red] {escape(error.message)}")
        sys.exit(error.exit_code)
