import calendar
import html
import re
import urllib.parse
from collections.abc import Callable
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from trenes.cli import alternatives, reports
from trenes.core.errors import TrenesError, UsageError
from trenes.core.models import Train, euros
from trenes.core.plans import Direction, Plan, Trip
from trenes.core.schedule import MONTHS, WEEKDAYS, day_text
from trenes.core.stations import title_name
from trenes.formatting import STATE_WORDS
from trenes.planning import planner
from trenes.storage import store

HOST = "127.0.0.1"
TRUSTED_HOSTS = ("127.0.0.1", "localhost")
MONTH = re.compile(r"\d{4}-\d{2}")
DIGITS = re.compile(r"\d+")
STYLE = """
body { font-family: system-ui, sans-serif; margin: 0; color: #1d1d1f; background: #f5f5f7; }
header { background: #1d1d1f; padding: 12px 24px; }
header a { color: #fff; font-weight: 600; text-decoration: none; }
main { max-width: 1100px; margin: 0 auto; padding: 24px; }
h1 { font-size: 1.6em; margin: 0 0 12px; }
h2 { font-size: 1.2em; margin: 28px 0 8px; }
table { border-collapse: collapse; width: 100%; background: #fff; }
th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid #e5e5ea; vertical-align: top; }
th { font-size: 0.85em; color: #6e6e73; font-weight: 600; }
td.num, th.num { text-align: right; white-space: nowrap; }
nav a { margin-right: 14px; }
code { background: #e8e8ed; padding: 2px 6px; border-radius: 4px; word-break: break-all; }
.note { color: #6e6e73; }
.paid { color: #1e7e34; }
.open, .unknown { color: #9a6700; }
.failed, .down { color: #c62828; }
.low { color: #1e7e34; }
.high { color: #c62828; }
.grid td { height: 90px; width: 14%; vertical-align: top; }
.grid td.out { background: #ececf0; color: #8e8e93; }
.grid .day { font-weight: 600; }
.grid .item { font-size: 0.85em; display: block; margin-top: 4px; }
.box { background: #fff; padding: 14px 16px; border-radius: 8px; margin-top: 12px; }
"""


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def link(*parts: str) -> str:
    return "/" + "/".join(urllib.parse.quote(part, safe="") for part in parts)


def trusted(host: str | None) -> bool:
    if not host:
        return False
    return urllib.parse.urlsplit(f"//{host}").hostname in TRUSTED_HOSTS


def page(title: str, body: str) -> str:
    return ("<!DOCTYPE html><html lang=\"es\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>{esc(title)} · trenes</title><style>{STYLE}</style></head><body>"
            f"<header><a href=\"{link()}\">trenes</a></header><main>{body}</main></body></html>")


def table(heads: list[str], rows: list[list[str]], numeric: frozenset[int] = frozenset()) -> str:
    head = "".join(f"<th class=\"{'num' if i in numeric else ''}\">{esc(text)}</th>" for i, text in enumerate(heads))
    body = "".join("<tr>" + "".join(f"<td class=\"{'num' if i in numeric else ''}\">{cell}</td>"
                                    for i, cell in enumerate(row)) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def command(text: str) -> str:
    return f"<p><code>{esc(text)}</code></p>"


def load(name: str) -> Plan:
    if store.existing_plan(name) is None:
        raise UsageError(f"No hay ningún plan {name!r}. Planes: {', '.join(store.plan_names()) or 'ninguno'}.")
    return store.load_plan(name)


def plan_total(doc: Plan) -> int | None:
    totals = [planner.total(t) for t in doc["trips"] if not t["skip"]]
    if not totals or any(x is None for x in totals):
        return None
    return sum(x for x in totals if x is not None)


def purchase_text(trip: Trip) -> str:
    if trip["skip"]:
        return "<span class=\"note\">saltado</span>"
    if not trip["bookings"]:
        return "<span class=\"note\">sin comprar</span>"
    parts = []
    for booking in trip["bookings"]:
        text = STATE_WORDS.get(booking["state"]) or booking["state"]
        if booking.get("locator"):
            text += f" {booking['locator']}"
        parts.append(f"<span class=\"{esc(booking['state'])}\">{esc(text)}</span>")
    return ", ".join(dict.fromkeys(parts))


def chosen(trip: Trip, direction: Direction) -> Train | None:
    for booking in trip["bookings"]:
        if direction in booking["trains"]:
            return planner.train_of(trip, direction, booking["trains"][direction])
    return None


def train_text(train: Train) -> str:
    return f"{train.leaves:%H:%M} {train.operator}"


def price_text(trip: Trip) -> str:
    total = planner.total(trip)
    if total is None:
        return "pendiente"
    return euros(total, any(planner.is_estimated(trip, b) for b in trip["bookings"]))


def leg_cell(doc: Plan, trip: Trip, direction: Direction) -> str:
    if direction not in planner.directions(trip):
        return "<span class=\"note\">-</span>"
    train = chosen(trip, direction)
    if train:
        return f"{esc(day_text(train.leaves.date()))}<br>{esc(train_text(train))}"
    why = planner.problem(doc, trip, direction)
    if why:
        return f"<span class=\"failed\">{esc(why)}</span>"
    best = planner.best_single(doc, trip, direction)
    if best:
        return f"{esc(day_text(best.leaves.date()))}<br><span class=\"note\">{esc(train_text(best))} sin comprar</span>"
    return "<span class=\"note\">sin trenes</span>"


def plans_page(query: dict[str, str]) -> str:
    rows = []
    for name in store.plan_names():
        doc = store.load_plan(name)
        a, b = planner.stations(doc)
        total = plan_total(doc)
        rows.append([f"<a href=\"{link('planes', name)}\">{esc(name)}</a>",
                     esc(f"{title_name(a.name)} → {title_name(b.name)}"), esc(len(doc["trips"])),
                     esc(euros(total) if total is not None else "pendiente")])
    listing = (table(["Plan", "Ruta", "Viajes", "Total"], rows, frozenset({2, 3})) if rows else
               "<p class=\"note\">No hay planes. Crea uno con <code>trenes plan</code>.</p>")
    body = f"<h1>Planes</h1>{listing}<p class=\"note\">Página de solo lectura. Los cambios se hacen con la CLI.</p>"
    return body


def nav(name: str, current: str) -> str:
    items = [("", "Viajes"), ("calendario", "Calendario"), ("historial", "Historial"), ("alternativas", "Alternativas")]
    return "<nav>" + "".join(
        f"<a href=\"{link('planes', name, key) if key else link('planes', name)}\""
        f"{' class=\"current\"' if key == current else ''}>{esc(text)}</a>" for key, text in items) + "</nav>"


def plan_page(name: str, query: dict[str, str]) -> str:
    doc = load(name)
    a, b = planner.stations(doc)
    total = plan_total(doc)
    rows = [[esc(t["n"]), leg_cell(doc, t, "out"), leg_cell(doc, t, "back"), esc(price_text(t)),
             purchase_text(t)] for t in doc["trips"]]
    budget = doc.get("budget_cents")
    if budget is None:
        money = "<p class=\"note\">Sin presupuesto.</p>"
    elif total is None:
        money = f"<p>Presupuesto {esc(euros(budget))}. Faltan precios o trenes por elegir.</p>"
    elif total <= budget:
        money = f"<p>Presupuesto {esc(euros(budget))}. Total {esc(euros(total))}. Cabe.</p>"
    else:
        money = f"<p>Presupuesto {esc(euros(budget))}. Total {esc(euros(total))}. <span class=\"failed\">No cabe.</span></p>"
    gaps = [g for t in doc["trips"] if not t["skip"] for g in planner.gaps(t)]
    notes = "".join(f"<li>{esc(g)}</li>" for g in gaps)
    notes_html = f"<h2>Avisos</h2><ul>{notes}</ul>" if gaps else ""
    people = ", ".join(doc["people"]) or "sin viajeros guardados"
    return (f"<h1>{esc(name)}</h1>"
            f"<p>{esc(title_name(a.name))} → {esc(title_name(b.name))} · {esc(people)}</p>"
            f"{nav(name, '')}"
            f"<h2>Viajes</h2>{table(['#', 'Ida', 'Vuelta', 'Total', 'Estado'], rows, frozenset({0}))}"
            f"<h2>Presupuesto</h2>{money}{notes_html}"
            f"<h2>Comandos</h2><p class=\"note\">Esta página no cambia nada. Para cambiar el plan, ejecuta:</p>"
            f"{command(f'trenes ver {name}')}{command(f'trenes editar {name} --viaje 1 --ida SERVICIO')}"
            f"{command(f'trenes comprar {name}')}")


def month_of(doc: Plan, query: dict[str, str]) -> tuple[int, int]:
    text = query.get("mes")
    if text is None:
        starts = [date.fromisoformat(t["out"]) for t in doc["trips"]]
        if not starts:
            raise UsageError("El plan no tiene viajes.")
        first = min(starts)
        return first.year, first.month
    if not MONTH.fullmatch(text):
        raise UsageError("El mes tiene que ser AAAA-MM, por ejemplo 2027-02.")
    year, month = map(int, text.split("-"))
    if not 1 <= month <= 12:
        raise UsageError("El mes tiene que estar entre 01 y 12.")
    return year, month


def calendar_page(name: str, query: dict[str, str]) -> str:
    doc = load(name)
    year, month = month_of(doc, query)
    events: dict[date, list[str]] = {}
    for trip in doc["trips"]:
        if trip["skip"]:
            continue
        state = trip["bookings"][0]["state"] if trip["bookings"] else "planned"
        leg = f"<span class=\"item {esc(state)}\">Viaje {esc(trip['n'])} · {esc(price_text(trip))}</span>"
        events.setdefault(date.fromisoformat(trip["out"]), []).append(leg)
        if trip["back"]:
            events.setdefault(date.fromisoformat(trip["back"]), []).append(
                f"<span class=\"item note\">Vuelta {esc(trip['n'])}</span>")
    weeks = []
    for week in calendar.Calendar(firstweekday=0).monthdatescalendar(year, month):
        cells = []
        for day in week:
            css = "" if day.month == month else " class=\"out\""
            items = "".join(events.get(day, [])) if day.month == month else ""
            cells.append(f"<td{css}><span class=\"day\">{day.day}</span>{items}</td>")
        weeks.append("<tr>" + "".join(cells) + "</tr>")
    head = "".join(f"<th>{esc(day_name)}</th>" for day_name in WEEKDAYS)
    previous = (year, month - 1) if month > 1 else (year - 1, 12)
    following = (year, month + 1) if month < 12 else (year + 1, 1)
    moves = (f"<a href=\"{link('planes', name, 'calendario')}?mes={previous[0]:04d}-{previous[1]:02d}\">Mes anterior</a>"
             f"<a href=\"{link('planes', name, 'calendario')}?mes={following[0]:04d}-{following[1]:02d}\">Mes siguiente</a>")
    return (f"<h1>{esc(name)}</h1>{nav(name, 'calendario')}"
            f"<h2>{esc(MONTHS[month - 1].capitalize())} {year}</h2><p>{moves}</p>"
            f"<table class=\"grid\"><thead><tr>{head}</tr></thead><tbody>{''.join(weeks)}</tbody></table>"
            f"<p class=\"note\">Muestra los viajes del plan. Para ver el precio de cada día del mes, ejecuta:</p>"
            f"{command(f'trenes precios ORIGEN DESTINO --mes {MONTHS[month - 1]}')}")


def history_page(name: str, query: dict[str, str]) -> str:
    trip = query.get("viaje")
    if trip is not None and not DIGITS.fullmatch(trip):
        raise UsageError("El viaje tiene que ser un número.")
    number = int(trip) if trip else None
    data = reports.history_data(name, number)
    doc = store.load_plan(name)
    rows = []
    for change in data["changes"]:
        found = planner.train_of(planner.trip_number(doc, change["trip"]), change["direction"], change["train"])
        label = (f"{planner.DIRECTION_WORDS[change['direction']]} {day_text(found.leaves.date())} "
                 f"{train_text(found)}" if found else change["train"])
        colour = ("low" if change["current_cents"] < change["first_cents"] else
                  "high" if change["current_cents"] > change["first_cents"] else "")
        rows.append([esc(change["trip"]), esc(label), esc(euros(change["first_cents"], change["estimated"])),
                     f"<span class=\"{colour}\">{esc(euros(change['current_cents'], change['estimated']))}</span>",
                     esc(euros(change["lowest_cents"], change["estimated"])), esc(change["observations"]),
                     esc(change["first_seen"][:10])])
    filters = "".join(f"<a href=\"{link('planes', name, 'historial')}?viaje={n}\">Viaje {n}</a>"
                      for n in (t["n"] for t in doc["trips"]))
    return (f"<h1>{esc(name)}</h1>{nav(name, 'historial')}"
            f"<p><a href=\"{link('planes', name, 'historial')}\">Todos</a> {filters}</p>"
            f"{table(['Viaje', 'Tren', 'Primero', 'Ahora', 'Mínimo', 'Consultas', 'Desde'], rows, frozenset({0, 2, 3, 4, 5}))}"
            f"<p class=\"note\">Precios guardados por la CLI. No predicen precios.</p>")


def alternatives_page(name: str, query: dict[str, str]) -> str:
    doc = load(name)
    head = f"<h1>{esc(name)}</h1>{nav(name, 'alternativas')}"
    if query.get("calcular") != "1":
        return (head + "<p>Busca fechas cercanas más baratas para cada viaje. Consulta los operadores, y puede tardar.</p>"
                f"<p><a href=\"{link('planes', name, 'alternativas')}?calcular=1\">Buscar fechas cercanas</a></p>"
                f"<p class=\"note\">Para aplicar un cambio, ejecuta:</p>{command(f'trenes cambios {name}')}")
    data = alternatives.look_for_changes(name, None, None, None, None, None, None, False, False).to_dict(False)
    sections = []
    for item in data["trips"]:
        trip = planner.trip_number(doc, item["n"])
        rows = []
        for option in item["suggestions"]:
            flags = ""
            if option["out"] != trip["out"]:
                flags += f" --ida {option['out']}"
            if trip["back"] and option["back"] != trip["back"]:
                flags += f" --vuelta {option['back']}"
            rows.append([esc(day_text(date.fromisoformat(option["out"]))),
                         esc(day_text(date.fromisoformat(option["back"]))) if option["back"] else "-",
                         esc(euros(option["total_cents"], option["estimated"])),
                         esc(euros(option["saving_cents"])),
                         f"<code>trenes cambios {esc(name)} --viaje {esc(item['n'])}{esc(flags)} --aplicar</code>"])
        current = euros(item["current_cents"]) if item["current_cents"] is not None else "-"
        body = (table(["Ida", "Vuelta", "Total", "Ahorro", "Comando"], rows, frozenset({2, 3})) if rows
                else "<p class=\"note\">No hay cambios que ahorren.</p>")
        sections.append(f"<h2>Viaje {esc(item['n'])}</h2><p>Precio actual: {esc(current)}</p>{body}")
    best = data["combination"]
    summary = ""
    if best["changes"]:
        trips = ", ".join(str(c["trip"]) for c in best["changes"])
        summary = (f"<h2>Mejor combinación</h2><p>Cambia los viajes {esc(trips)}. Total {esc(euros(best['total_cents']))}. "
                   f"Ahorras {esc(euros(best['saving_cents']))}.</p>"
                   f"{command(f'trenes cambios {name} --aplicar')}")
    failed = "".join(f"<li>{esc(text)}</li>" for text in data["failed"])
    failed_html = f"<h2>Sin respuesta</h2><ul>{failed}</ul>" if failed else ""
    return head + "".join(sections) + summary + failed_html


VIEWS: dict[str, Callable[[str, dict[str, str]], str]] = {
    "": plan_page, "calendario": calendar_page, "historial": history_page, "alternativas": alternatives_page,
}


def route(path: str, query: dict[str, str]) -> tuple[int, str]:
    parts = [urllib.parse.unquote(part) for part in path.split("/") if part]
    if not parts:
        return 200, page("Planes", plans_page(query))
    if parts[0] == "planes" and 2 <= len(parts) <= 3:
        view = parts[2] if len(parts) == 3 else ""
        if view in VIEWS:
            name = parts[1]
            return 200, page(name, VIEWS[view](name, query))
    return 404, page("No encontrado", "<h1>No encontrado</h1><p><a href=\"/\">Volver a los planes</a></p>")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if not trusted(self.headers.get("Host")):
            return self.send("Host no permitido. Abre la página desde 127.0.0.1 o localhost.", 403, "text/plain")
        address = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(address.query))
        try:
            status, body = route(address.path, query)
        except TrenesError as error:
            status, body = 400, page("Error", f"<h1>Error</h1><p>{esc(error.message)}</p>")
        self.send(body, status)

    def send(self, body: str, status: int, kind: str = "text/html") -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        pass


def make_server(port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((HOST, port), Handler)


def serve(port: int) -> None:
    try:
        server = make_server(port)
    except OSError:
        raise UsageError(f"No se puede usar el puerto {port}. Elige otro con --puerto.") from None
    print(f"Interfaz web en http://{HOST}:{server.server_address[1]}/ · Ctrl+C para parar", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
