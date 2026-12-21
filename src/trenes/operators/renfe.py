import base64
import json
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from datetime import time as clock
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx

from trenes import __version__
from trenes.core.errors import ApiChangedError, BlockedError, TrenesError, UpstreamError
from trenes.core.models import Fare, Offer, SearchResult, Train
from trenes.core.schedule import MADRID, Window
from trenes.core.stations import Station, names

from . import renfe_legacy, retry

name = "renfe"
needs_browser = False
WEB = "https://venta.rsv.renfe.com"
FORM = "https://www.renfe.com/es/es/buscador-billetes"
API = "https://api.rsv.renfe.com"
CONFIG_URL = f"{WEB}/config/arch-config.json"
TOKEN_PATH = "/user/external-users-login/v1/tokens/public"
TIMETABLE_PATH = "/browsing/traveloptions/v1/search-travel"
FARES_PATH = "/browsing/journey/v1/orientations/journey-search"
FIRST_NEW_SHOP_DAY = date(2027, 1, 25)
USER_AGENT = f"trenes-cli/{__version__}"
SEARCH_SPACING = 0.5
FARE_BATCH = 3
TERMINAL = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
EXTRA_WORDS = (("asiento", ("asiento",)), ("silencio", ("silencio",)), ("mascota", ("mascota",)),
               ("bicicleta", ("bici",)), ("equipaje", ("maleta",)))
FARE_EXTRAS = {
    "SC_F_ELIGE": (("cambios",),), "SC_F_ECONFORT": (("cambios",), ("asiento-xl",)),
    "SC_F_PREMIUM": (("cambios",), ("reembolso",), ("asiento-xl",), ("comida",)),
}
SHAPE_ERRORS = (KeyError, IndexError, TypeError, AttributeError, ValueError)

_pace = threading.Lock()
_last_search = [0.0]


def wait_turn() -> None:
    with _pace:
        wait = SEARCH_SPACING - (time.monotonic() - _last_search[0])
        if wait > 0:
            time.sleep(wait)
        _last_search[0] = time.monotonic()


class Client:
    def __init__(self, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(timeout=retry.TIMEOUT, transport=transport, http2=transport is None, follow_redirects=False,
                                  headers={"user-agent": USER_AGENT, "accept-language": "es-ES"})
        self._lock = threading.Lock()
        self._headers: dict[str, str] | None = None
        self._expires = 0.0

    def close(self) -> None:
        self._http.close()

    def request(self, method: str, url: str, headers: dict[str, str], body: object = None) -> Any:
        for attempt in range(retry.ATTEMPTS):
            last = attempt == retry.ATTEMPTS - 1
            try:
                response = self._http.request(method, url, headers=headers, json=body)
            except httpx.TimeoutException:
                if last:
                    raise UpstreamError("Renfe no ha respondido a tiempo.") from None
                time.sleep(retry.delay(attempt))
                continue
            except httpx.RequestError as err:
                if last:
                    raise UpstreamError(f"Ha fallado la conexión con Renfe ({type(err).__name__}).") from None
                time.sleep(retry.delay(attempt))
                continue
            html = "html" in response.headers.get("content-type", "").lower()
            if response.status_code in (401, 403, 429) or html or 300 <= response.status_code < 400:
                raise BlockedError(f"Renfe ha rechazado la consulta ({response.status_code}). Espera antes de volver a intentarlo.")
            if response.status_code >= 500:
                if last:
                    raise UpstreamError(f"Renfe tiene un error en su servidor ({response.status_code}).")
                time.sleep(retry.delay(attempt))
                continue
            if response.status_code != 200:
                raise ApiChangedError(f"Renfe no acepta la consulta ({response.status_code}).")
            try:
                return response.json()
            except ValueError:
                raise ApiChangedError("La respuesta de Renfe no es JSON.") from None
        raise AssertionError

    def _session(self) -> dict[str, str]:
        with self._lock:
            if self._headers and time.time() < self._expires:
                return self._headers
            try:
                key = self.request("GET", CONFIG_URL, {"accept": "application/json"})["arch"]["security"]["apiKey"]
                answer = self.request("GET", API + TOKEN_PATH,
                                      {"accept": "application/json", "x-api-key": key, "channel": "VLP"})
                token = answer["accessToken"]
                payload = token.split(".")[1]
                claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
            except SHAPE_ERRORS:
                raise ApiChangedError("La sesión de Renfe tiene un formato inesperado.") from None
            headers = {
                "accept": "application/json, text/plain, */*", "authorization": f"Bearer {token}", "x-api-key": key,
                "channel": "VLP", "session-id": str(uuid.uuid4()), "origin": WEB, "referer": f"{WEB}/",
            }
            terminal = claims.get("custom:terminal_id")
            if isinstance(terminal, str) and TERMINAL.fullmatch(terminal):
                headers["x-terminal-id"] = terminal
            self._headers, self._expires = headers, time.time() + min(int(answer.get("expiresIn") or 1800), 1800) - 60
            return headers

    def post(self, path: str, body: object) -> Any:
        return self.request("POST", API + path, self._session(), body)


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _route_key(pairs: list[tuple[str, datetime]]) -> str:
    return "|".join(f"{service}@{moment:%Y-%m-%dT%H:%M}" for service, moment in pairs)


def timetable_request(origin: Station, destination: Station, day: date) -> dict:
    start = datetime.combine(day, clock.min, MADRID)
    end = datetime.combine(day + timedelta(days=1), clock.min, MADRID)
    fmt = "%Y-%m-%dT%H:%M:%S.000Z"
    return {
        "depart_after_datetime": start.astimezone(timezone.utc).strftime(fmt),
        "depart_before_datetime": end.astimezone(timezone.utc).strftime(fmt),
        "travel_path": [{"code": origin.code}, {"code": destination.code}],
        "direction": "OUTBOUND",
    }


def parse_timetable(doc: dict) -> list[dict]:
    rows, seen = [], set()
    try:
        for option in doc["travel_options"]:
            if any(not p.get("service_name") for p in option["travel_path"]):
                continue
            legs = [{
                "origin": p["origin_stop_code"], "destination": p["destination_stop_code"],
                "departure": _utc(p["departure_datetime"]), "arrival": _utc(p["arrival_datetime"]),
                "service": p["service_name"], "type": p["service_type_code"], "date": p["schedule_date"],
                "tz": ZoneInfo(p.get("departure_datetime_timezone") or "Europe/Madrid"),
                "arrival_tz": ZoneInfo(p.get("arrival_datetime_timezone") or "Europe/Madrid"),
            } for p in option["travel_path"]]
            start = ("+".join(x["service"] for x in legs), legs[0]["departure"])
            if start in seen:
                continue
            seen.add(start)
            rows.append({"legs": legs, "key": _route_key([(x["service"], x["departure"]) for x in legs]),
                         "local": legs[0]["departure"].astimezone(legs[0]["tz"])})
    except SHAPE_ERRORS:
        raise ApiChangedError("Los horarios de Renfe tienen un formato inesperado.") from None
    return rows


def transfers(doc: dict) -> int:
    return sum(any(not p.get("service_name") for p in o["travel_path"]) for o in doc["travel_options"])


CHILD_AGE = 8


def passengers(adults: int, children: int) -> list[dict]:
    kinds = [{"type": "A"}] * adults + [{"type": "P", "age": CHILD_AGE}] * children
    return [{"disability_type": "SD", **kind, "id": f"passenger_{n}", "travel_passes": [], "discount_cards": []}
            for n, kind in enumerate(kinds, 1)]


def fares_request(origin: Station, destination: Station, day: date, rows: list[dict], adults: int,
                  children: int = 0) -> dict:
    return {
        "is_aftersales": False,
        "passengers": passengers(adults, children),
        "travels": [{
            "direction": "outbound", "origin": origin.code, "destination": destination.code,
            "excluded_product_types": ["DG", "BK"], "id": "travel_outbound", "departure": day.isoformat(),
            "routes": [{"legs": [{
                "origin": leg["origin"], "destination": leg["destination"], "departure": _stamp(leg["departure"]),
                "arrival": _stamp(leg["arrival"]), "service_name": leg["service"], "service_type": leg["type"],
                "service_schedule_date": leg["date"],
            } for leg in row["legs"]]} for row in rows],
        }],
        "promos": [],
    }


def _covers(item: dict) -> tuple[str, ...] | None:
    text = item.get("name", "").lower()
    if item.get("product_type") == "FB":
        return ("comida",)
    if item.get("product_type") == "AU":
        return tuple(code for word, code in (("cambios", "cambios"), ("reembolso", "reembolso")) if word in text) or None
    if item.get("product_type") not in ("SF", "MD", "PR", "LU"):
        return None
    return next((codes for word, codes in EXTRA_WORDS if word in text), None)


def offers(bundle: dict, legs: int) -> list[Offer] | None:
    items = bundle.get("items")
    if not items:
        return None
    family = bundle.get("product_family_id") or ""
    found = [Offer("incluido", codes, 0) for codes in FARE_EXTRAS.get(family, ())]
    if not any("AVLO" in (i.get("product_code") or "") for i in items):
        found.append(Offer("incluido", ("maleta",), 0, 2))
    groups: dict[tuple[str, ...], dict[str, tuple[int, str]]] = {}
    for item in items:
        codes = _covers(item)
        if item.get("required") or not codes or not item.get("passenger_fares"):
            continue
        cents = round(item["passenger_fares"][0]["price"] * 100)
        name = item["name"].split(" - ")[0].strip()
        for leg in item.get("leg_ids") or []:
            old = groups.setdefault(codes, {}).get(leg)
            if old is None or cents < old[0]:
                groups[codes][leg] = cents, name
    for codes, by_leg in groups.items():
        prices = list(by_leg.values())
        if codes == ("comida",):
            found.append(Offer(min(prices)[1], codes, min(prices)[0]))
        elif len(by_leg) == legs:
            found.append(Offer(prices[0][1], codes, sum(cents for cents, _ in prices)))
    return found


def parse_fares(doc: dict, direction: str = "outbound") -> dict[str, dict]:
    out = {}
    try:
        offer = doc["data"]["offer"]
        families = {f["id"]: f.get("name") for f in offer.get("product_families") or []}
        travel = next(t for t in offer["travels"] if t["direction"] == direction)
        for route in travel["routes"]:
            legs = route["legs"]
            fares = [Fare(families.get(b.get("product_family_id")) or str(b.get("product_family_id")),
                          round(b["price"] * 100), b.get("product_family_id"), offers(b, len(legs)))
                     for b in route.get("bundles") or [] if isinstance(b.get("price"), (int, float))]
            kinds = [(leg.get("service_type") or {}).get("name") or "Renfe" for leg in legs]
            key = _route_key([(leg["service_name"], _utc(leg["departure_station"]["departure_timestamp"]))
                              for leg in legs])
            out[key] = {"fares": sorted(fares, key=lambda f: f.total_cents), "kind": " + ".join(kinds),
                        "available": (route.get("bundle_availability") or {}).get("availability") is not False}
    except (*SHAPE_ERRORS, StopIteration):
        raise ApiChangedError("Los precios de Renfe tienen un formato inesperado.") from None
    return out


def _new_shop(client: Client, origin: Station, destination: Station, day: date, adults: int,
              window: Window, children: int = 0) -> tuple[list[Train], int]:
    doc = client.post(TIMETABLE_PATH, timetable_request(origin, destination, day))
    rows, hidden = parse_timetable(doc), transfers(doc)
    rows = [r for r in rows if window.contains(r["local"])]
    batches = [rows[i:i + FARE_BATCH] for i in range(0, len(rows), FARE_BATCH)]
    prices: dict[str, dict] = {}
    with ThreadPoolExecutor(3) as pool:
        for answer in pool.map(lambda b: client.post(FARES_PATH, fares_request(origin, destination, day, b, adults, children)),
                            batches):
            prices.update(parse_fares(answer))
    if rows and not any(r["key"] in prices for r in rows):
        raise ApiChangedError("Los precios de Renfe no coinciden con los horarios.")
    label = names()
    trains = []
    for row in rows:
        first, last = row["legs"][0], row["legs"][-1]
        hit = prices.get(row["key"], {"fares": [], "kind": "Renfe", "available": False})
        trains.append(Train(
            "renfe", "+".join(leg["service"] for leg in row["legs"]), hit["kind"], row["local"].isoformat(),
            last["arrival"].astimezone(last["arrival_tz"]).isoformat(), label.get(first["origin"], first["origin"]),
            label.get(last["destination"], last["destination"]), len(row["legs"]) - 1,
            hit["available"] and bool(hit["fares"]), hit["fares"]))
    return trains, hidden


def search(client: Client, origin: Station, destination: Station, day: date, adults: int,
           window: Window = Window(), children: int = 0) -> SearchResult:
    wait_turn()
    hidden = 0
    try:
        if day < FIRST_NEW_SHOP_DAY:
            trains = [t for t in renfe_legacy.search(origin, destination, day, adults + children)
                      if window.contains(t.leaves)]
            for train in trains:
                train.estimated = bool(children)
        else:
            trains, hidden = _new_shop(client, origin, destination, day, adults, window, children)
    except TrenesError as err:
        return SearchResult("renfe", day, err.kind, message=err.message)
    now = datetime.now(timezone.utc)
    trains = sorted((t for t in trains if t.leaves > now), key=lambda t: t.leaves)
    for train in trains:
        train.fetched_at = now.isoformat(timespec="seconds")
    note = (f"Hay {hidden} {'conexiones' if hidden > 1 else 'conexión'} con cambio de estación en una misma ciudad. "
            f"No se {'muestran' if hidden > 1 else 'muestra'}.") if hidden else None
    return SearchResult("renfe", day, "ok" if trains else "no_trains", trains, note)


def same_shop(day: date, back: date) -> bool:
    return (day < FIRST_NEW_SHOP_DAY) == (back < FIRST_NEW_SHOP_DAY)


def link(origin: Station, destination: Station, day: date, back: date | None = None) -> tuple[str, list[str]]:
    query = {"origin": origin.code, "destination": destination.code, "departure-date": day.isoformat()}
    if back or day >= FIRST_NEW_SHOP_DAY:
        query["return-date"] = (back or day).isoformat()
    steps = [] if back else ["Marca «Solo ida»."]
    return f"{FORM}?{urlencode(query)}", steps
