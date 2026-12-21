import html
import json
import re
import secrets
import string
import time
from datetime import date, datetime, timedelta
from typing import Any, cast
from urllib.parse import quote, urlencode, urljoin, urlsplit

import httpx

from trenes import __version__
from trenes.core.errors import ApiChangedError, BlockedError, UpstreamError
from trenes.core.models import Fare, Train
from trenes.core.schedule import MADRID
from trenes.core.stations import Station, names
from trenes.operators import retry

HOST = "https://venta.renfe.com"
WWW = "https://www.renfe.com"
SEARCH_URL = f"{HOST}/vol/buscarTren.do?Idioma=es&Pais=ES"
RESULTS_PATH = "/vol/buscarTrenEnlaces.do"
CALLS = f"{HOST}/vol/dwr/call/plaincall"
SESSION_ID = re.compile(r'r\.handleCallback\("0","0","([A-Za-z0-9$*_.!-]{8,64})"\)')
TRAINS_CALL = 'r.handleCallback("1","0",'
PRICE = re.compile(r"(\d{1,5})(?:,(\d{1,2}))?")
TOKEN = re.compile(r"""
    (?P<string>"(?:[^"\\\x00-\x1f]|\\.)*")
  | (?P<key>[A-Za-z_$][A-Za-z0-9_$]*)(?=\s*:)
  | (?P<word>true|false|null)
  | (?P<number>-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)
  | (?P<open>[{\[]) | (?P<close>[}\]]) | (?P<mark>[:,]) | (?P<space>\s+)
""", re.VERBOSE)


class Retry(UpstreamError):
    pass


def search(origin: Station, destination: Station, day: date, adults: int,
           transport: httpx.BaseTransport | None = None) -> list[Train]:
    for attempt in range(retry.ATTEMPTS):
        try:
            with httpx.Client(timeout=retry.LEGACY_TIMEOUT, transport=transport, http2=transport is None, follow_redirects=False,
                              headers={"user-agent": f"trenes-cli/{__version__}", "accept-language": "es-ES"}) as http:
                return parse(_fetch(http, origin, destination, day, adults), adults)
        except Retry:
            if attempt == retry.ATTEMPTS - 1:
                raise
            time.sleep(retry.delay(attempt))
    raise AssertionError


def _send(http: httpx.Client, method: str, url: str, **kw) -> httpx.Response:
    try:
        response = http.request(method, url, **kw)
    except httpx.TimeoutException:
        raise Retry("La web antigua de Renfe no ha respondido a tiempo.") from None
    except httpx.RequestError as err:
        raise Retry(f"Ha fallado la conexión con la web antigua de Renfe ({type(err).__name__}).") from None
    if response.status_code in (403, 429):
        raise BlockedError(f"La web antigua de Renfe ha rechazado la consulta ({response.status_code}).")
    if response.status_code in (500, 502):
        raise Retry(f"La web antigua de Renfe tiene un error en su servidor ({response.status_code}).")
    if response.status_code > 502:
        raise UpstreamError(f"La web antigua de Renfe no está disponible ({response.status_code}).")
    return response


def _dwr(http: httpx.Client, call: str, lines: list[str], headers: dict[str, str] | None = None) -> str:
    response = _send(http, "POST", f"{CALLS}/{call}.dwr", content="\n".join(lines) + "\n", headers={
        "content-type": "text/plain", "origin": HOST, "referer": HOST + RESULTS_PATH, **(headers or {})})
    if response.status_code != 200 or "html" in response.headers.get("content-type", "").lower():
        raise BlockedError("La web antigua de Renfe ha enviado una página en lugar de datos.")
    return response.text


def _station_key(station: Station) -> str:
    return f"0071,{station.code},{'null' if station.group else station.code}"


def _random(n: int) -> str:
    return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(n))


def _fetch(http: httpx.Client, origin: Station, destination: Station, day: date, adults: int) -> Any:
    shown = day.strftime("%d/%m/%Y")
    form = {
        "tipoBusqueda": "autocomplete", "currenLocation": "menuBusqueda", "vengoderenfecom": "SI",
        "desOrigen": origin.name.upper(), "desDestino": destination.name.upper(),
        "cdgoOrigen": _station_key(origin), "cdgoDestino": _station_key(destination), "idiomaBusqueda": "ES",
        "FechaIdaSel": shown, "FechaVueltaSel": "", "_fechaIdaVisual": shown, "_fechaVueltaVisual": "",
        "minPriceDeparture": "false", "minPriceReturn": "false", "adultos_": str(adults), "ninos_": "0",
        "ninosMenores": "0", "codPromocional": "", "plazaH": "false", "sinEnlace": "false", "conMascota": "false",
        "conBicicleta": "false", "asistencia": "false", "Idioma": "es", "Pais": "ES", "franjaHoraI": "",
        "franjaHoraV": "",
    }
    response = _send(http, "POST", SEARCH_URL, content=urlencode(form), headers={
        "content-type": "application/x-www-form-urlencoded", "origin": WWW, "referer": f"{WWW}/"})
    target = urljoin(SEARCH_URL, response.headers.get("location", ""))
    parts = urlsplit(target)
    if response.status_code != 302 or (parts.scheme, parts.netloc, parts.path) != ("https", "venta.renfe.com",
                                                                                  RESULTS_PATH):
        raise BlockedError("La web antigua de Renfe no ha abierto los resultados. Puede haber una sala de espera.")
    page = _send(http, "GET", target, headers={"referer": f"{WWW}/"})
    if page.status_code != 200 or "trainEnlacesManager" not in page.text:
        raise BlockedError("La web antigua de Renfe no ha abierto los resultados. Puede haber una sala de espera.")
    path = quote(RESULTS_PATH, safe="")
    match = SESSION_ID.search(_dwr(http, "__System.generateId", [
        "callCount=1", "c0-scriptName=__System", "c0-methodName=generateId", "c0-id=0", "batchId=0", "instanceId=0",
        f"page={path}", "scriptSessionId=", "windowName="]))
    if not match:
        raise ApiChangedError("La web antigua de Renfe no ha dado una sesión.")
    http.cookies.set("DWRSESSIONID", match[1], domain="venta.renfe.com", path="/vol")
    fields = {
        "origen": origin.code, "destino": destination.code, "fechaSalida": shown, "fechaVuelta": "", "trayecto": "I",
        "idaVuelta": "", "adultos": str(adults), "ninos": "0", "ninosMenores": "0", "sinEnlace": "false",
        "conMascota": "false", "conBicicleta": "false", "plazaH": "false", "atendo": "false", "tipoFranjaI": "",
        "horaFranjaIda": "", "tipoFranjaV": "", "horaFranjaVuelta": "", "codPromo": "",
    }
    lines = ["callCount=1", "nextReverseAjaxIndex=0", "c0-scriptName=trainEnlacesManager",
             "c0-methodName=getTrainsList", "c0-id=0"]
    lines += [f"c0-e{n}=string:{quote(v, safe='')}" for n, v in enumerate(fields.values(), 1)]
    refs = ", ".join(f"{name}:reference:c0-e{n}" for n, name in enumerate(fields, 1))
    lines += [f"c0-param0=Object_Object:{{{refs}}}", "batchId=1", "instanceId=0", f"page={path}",
              f"scriptSessionId={match[1]}/{_random(10)}-{_random(9)}", "windowName="]
    summary = ", ".join({"true": "1", "false": "0"}.get(v, v) for v in fields.values()).strip()
    text = _dwr(http, "trainEnlacesManager.getTrainsList", lines, {"akamai-key": summary})
    start = text.find(TRAINS_CALL)
    if start < 0:
        raise UpstreamError("La web antigua de Renfe no ha dado la lista de trenes.")
    return read_literal(text, start + len(TRAINS_CALL))


def read_literal(text: str, start: int = 0) -> object:
    parts, depth, i = [], 0, start
    while True:
        token = TOKEN.match(text, i)
        if token is None:
            raise ApiChangedError("No se puede leer la lista de trenes de la web antigua de Renfe.")
        i, kind, part = token.end(), token.lastgroup, token.group()
        if kind == "key":
            part = json.dumps(part)
        elif kind == "string":
            part = re.sub(r"\\(.)", lambda m: "'" if m[1] == "'" else m[0], part)
        depth += {"open": 1, "close": -1}.get(kind or "", 0)
        parts.append(part)
        if depth <= 0 and kind in ("string", "word", "number", "close"):
            break
    try:
        return json.loads("".join(parts))
    except ValueError:
        raise ApiChangedError("No se puede leer la lista de trenes de la web antigua de Renfe.") from None


def _at(day: date, hour: str) -> datetime:
    h, m = hour.split(":")[:2]
    return datetime(day.year, day.month, day.day, int(h), int(m), tzinfo=MADRID)


def parse(doc: dict, adults: int) -> list[Train]:
    try:
        if doc["listadoTrenes"] is None:
            raise UpstreamError("La web antigua de Renfe no muestra trenes en este momento.")
        (listing,) = doc["listadoTrenes"]
        if listing.get("hayError") is True:
            raise UpstreamError("La web antigua de Renfe ha dado un error en esta búsqueda.")
        return [_train(row, adults) for row in listing.get("listviajeViewEnlaceBean") or []]
    except (KeyError, IndexError, TypeError, AttributeError, ValueError):
        raise ApiChangedError("La lista de trenes de la web antigua de Renfe tiene un formato inesperado.") from None


def _train(row: dict, adults: int) -> Train:
    label, legs = names(), []
    for leg in row["trayectos"]:
        day = date.fromisoformat(leg["fecha"])
        departure, arrival = _at(day, leg["horaSalida"]), _at(day, leg["horaLlegada"])
        if arrival <= departure:
            arrival = _at(day + timedelta(days=1), leg["horaLlegada"])
        legs.append((leg["cdgoTren"], leg.get("tipoTren") or "Renfe", departure, arrival,
                     leg["cdgoEstacionOrigenTrayecto"], leg["cdgoEstacionDestinoTrayecto"]))
    fares = []
    for fare in row.get("tarifasDisponibles") or []:
        price = cast(re.Match[str], PRICE.fullmatch(fare["precioTarifa"]))
        cents = int(price[1]) * 100 + int((price[2] or "0").ljust(2, "0"))
        fares.append(Fare(html.unescape(fare.get("titulo") or "Renfe"), cents * adults))
    fares.sort(key=lambda f: f.total_cents)
    on_sale = (row.get("razonNoDisponible") in ("", "8") and row.get("completo") is not True
               and not (row.get("soloPlazaH") is True and row.get("plazaHDisponible") is True) and bool(fares))
    return Train("renfe", "+".join(leg[0] for leg in legs), " + ".join(leg[1] for leg in legs),
                 legs[0][2].isoformat(), legs[-1][3].isoformat(), label.get(legs[0][4], legs[0][4]),
                 label.get(legs[-1][5], legs[-1][5]), len(legs) - 1, on_sale, fares)
