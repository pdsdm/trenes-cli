import json
import re
import subprocess
import sys
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta, timezone
from typing import cast
from urllib.parse import quote

from trenes.browser import Session
from trenes.core.errors import ApiChangedError, TrenesError, UsageError
from trenes.core.models import Fare, Offer, SearchResult, Train
from trenes.core.schedule import MADRID, MONTHS, day_text
from trenes.core.stations import IRYO_CODES, Station, iryo_serves, names, normalise
from trenes.storage import store

name = "iryo"
needs_browser = True
BASE = "https://iryo.eu/es/booking/travels"
CLIENT = "eyJjbGllbnRJZCI6ImIyYyIsImNoYW5uZWwiOiIiLCJpc1JlcXVlc3RQYXJhbSI6dHJ1ZX0%3D"
ITEM = re.compile(r"(?<![\d:.,])(?P<time>[01]?\d|2[0-3]):(?P<minute>[0-5]\d)(?![\d:])(?!\s*h\b)"
                  r"|(?<![\d.,])(?P<price>\d{1,4}(?:[.,]\d{1,2})?)\s*(?:€|EUR\b)")
CITY_ALIASES = {"alacant": "alicante"}
CITY_WORDS = re.compile(r"\bciudad real\b|\w+")
FARE_NAMES = re.compile(r"(?:(?:inicial|singular|infinita|bistro|desde|eur) ?)*")
NOT_A_FARE = re.compile(r"\b(?:complet[oa]s?|agotad[oa]s?|sin plazas|no disponible|ahorra|anade|mascota|extras?)\b")
MAX_MINUTES = 8 * 60
SEAT = Offer("Selección de asiento", ("asiento",), 500, approx=True)
PET = Offer("Mascota", ("mascota",), 1000, approx=True)


def _free(*codes: str) -> list[Offer]:
    return [Offer("incluido", (code,), 0, approx=True) for code in codes]


EXTRAS = {
    "PT_FLEX2": [SEAT, PET],
    "PS_FLEX2": [SEAT, PET, Offer("Maleta grande", ("maleta",), 1000, approx=True), *_free("cambios")],
    "PS_CFFLEX2": [SEAT, PET, *_free("asiento-xl", "maleta", "cambios")],
    "PI_GRFLEX2": [PET, *_free("asiento", "asiento-xl", "maleta", "cambios", "reembolso", "comida")],
}
API = "api.iryo.eu/b2c/availability/search"


CARD_CODES = {"familia-general": "FAM", "familia-especial": "FAMS"}


def link(origin: Station, destination: Station, day: date, adults: int = 1, back: date | None = None,
         cards: Sequence[str | None] = (), children: int = 0, babies: int = 0) -> str:
    def encode(value: object) -> str:
        return quote(json.dumps(value, separators=(",", ":")), safe=":,")

    a, b = origin.code_for("iryo"), destination.code_for("iryo")
    codes = [CARD_CODES.get(cards[n] or "") if n < len(cards) else None for n in range(adults)]
    passengers = [{"type": "AD", "discountCards": [{"code": code}] if code else [], "id": f"passenger_{n}"}
                  for n, code in enumerate(codes, 1)]
    kids = ["CH"] * children + ["IN"] * babies
    passengers += [{"type": kind, "discountCards": [], "id": f"passenger_{n}"} for n, kind in enumerate(kids, adults + 1)]
    first = next((code for code in codes if code), None)
    discount = f"{first}&applyAllPassengers=false" if first else "%5B%5D"
    travels = [{"origin": a, "destination": b, "direction": "outbound", "departure": day.isoformat()}]
    if back:
        travels.append({"origin": b, "destination": a, "direction": "inbound", "departure": back.isoformat()})
    return (f"{BASE}?passengers={encode(passengers)}&origin={encode({'uicStationCode': a, 'uicCountryCode': '71'})}"
            f"&destination={encode({'uicStationCode': b, 'uicCountryCode': '71'})}&discount={discount}"
            f"&payWithPoints=false&currency=&travels={encode(travels)}&tripDirection=outbound"
            f"&tripIntention=forLeisure&passengerHSelected=false&client={CLIENT}")


def browser() -> Session:
    return Session("Iryo", API, store.home() / "iryo-chrome")


def request(origin: Station, destination: Station, day: date, adults: int) -> dict:
    a, b = origin.code_for("iryo"), destination.code_for("iryo")
    return {"passengers": [{"id": f"passenger_{n}", "type": "AD"} for n in range(1, adults + 1)],
            "travels": [{"origin": a, "destination": b, "direction": "outbound", "departure": day.isoformat()}]}


def parse(doc: dict, origin: Station, destination: Station) -> list[Train]:
    trains = []
    try:
        offer = doc["data"]["offer"]
        labels = {product: n["name"] for n in offer["commercial_proposals"]["names"] for product in n["products"]}
        for travel in offer["travels"]:
            for route in travel["routes"]:
                legs = route["legs"]
                leaves = datetime.strptime(legs[0]["departure_station"]["departure_timestamp"], "%Y-%m-%dT%H:%M:%S%z")
                arrives = datetime.strptime(legs[-1]["arrival_station"]["arrival_timestamp"], "%Y-%m-%dT%H:%M:%S%z")
                fares: dict[str, Fare] = {}
                for bundle in route.get("bundles") or []:
                    name = labels.get(bundle["items"][0]["product_code"])
                    if name and bundle.get("price") is not None:
                        fare = Fare(name, round(bundle["price"] * 100), bundle["product_family_id"],
                                    EXTRAS.get(bundle["items"][0]["product_code"]))
                        if name not in fares or fare.total_cents < fares[name].total_cents:
                            fares[name] = fare
                available = bool(route["bundle_availability"]["availability"]) and bool(fares)
                trains.append(Train(
                    "iryo", f"{leaves.astimezone(MADRID):%H%M}", "iryo", leaves.isoformat(), arrives.isoformat(),
                    origin.name, destination.name, len(legs) - 1, available,
                    sorted(fares.values(), key=lambda f: f.total_cents), route["id"]))
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        raise ApiChangedError("La respuesta de Iryo tiene un formato inesperado.") from None
    return sorted(trains, key=lambda t: t.leaves)


def search(browser: Session, origin: Station, destination: Station, day: date, adults: int) -> SearchResult:
    if not iryo_serves(origin, destination):
        return SearchResult("iryo", day, "not_served", message="Iryo no hace esta ruta.")
    try:
        answer = browser.fetch(link(origin, destination, day, adults), request(origin, destination, day, adults))
        trains = parse(answer, origin, destination)
    except TrenesError as err:
        return SearchResult("iryo", day, err.kind, message=err.message)
    now = datetime.now(timezone.utc)
    trains = [t for t in trains if t.leaves > now and t.leaves.astimezone(MADRID).date() == day]
    for train in trains:
        train.fetched_at = now.isoformat(timespec="seconds")
    return SearchResult("iryo", day, "ok" if trains else "no_trains", trains)


def make_train(origin: Station, destination: Station, day: date, leaves: time, arrives: time,
               cents_each: int, adults: int) -> Train:
    departure = datetime.combine(day, leaves, MADRID)
    arrival = datetime.combine(day, arrives, MADRID)
    if arrival <= departure:
        arrival += timedelta(days=1)
    return Train("iryo", f"{leaves:%H%M}", "iryo", departure.isoformat(), arrival.isoformat(), origin.name,
                 destination.name, 0, True, [Fare("iryo", cents_each * adults)], estimated=adults > 1,
                 fetched_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))


def parse_text(text: str, origin: Station, destination: Station, day: date, adults: int) -> list[Train]:
    items: list[tuple[str, int | time, int, int]] = []
    for match in ITEM.finditer(text):
        if match["price"]:
            items.append(("price", round(float(match["price"].replace(",", ".")) * 100), match.start(), match.end()))
        else:
            items.append(("time", time(int(match["time"]), int(match["minute"])), match.start(), match.end()))
    trains: dict[str, Train] = {}
    i = 0
    while i + 2 < len(items):
        (a, leaves, *_), (b, arrives, _, arrived), (c, _, first, _) = items[i:i + 3]
        gap = 0
        if isinstance(leaves, time) and isinstance(arrives, time):
            gap = (arrives.hour * 60 + arrives.minute - leaves.hour * 60 - leaves.minute) % (24 * 60)
        if c != "price" or not isinstance(leaves, time) or not isinstance(arrives, time) or not 0 < gap <= MAX_MINUTES:
            i += 1
            continue
        if NOT_A_FARE.search(normalise(text[arrived:first])):
            i += 2
            continue
        end = i + 2
        prices: list[int] = []
        while end < len(items) and items[end][0] == "price" and (not prices or FARE_NAMES.fullmatch(
                normalise(text[items[end - 1][3]:items[end][2]]))):
            prices.append(cast(int, items[end][1]))
            end += 1
        positive = [p for p in prices if p >= 500]
        if positive:
            train = make_train(origin, destination, day, leaves, arrives, min(positive), adults)
            trains.setdefault(train.key, train)
        i = end
    return sorted(trains.values(), key=lambda t: t.leaves)


def _city(station: Station) -> str:
    words = CITY_WORDS.findall(normalise(station.name))
    return next((CITY_ALIASES.get(w, w) for w in words if CITY_ALIASES.get(w, w) not in ("camp", "de")), "")


def _cities() -> set[str]:
    label = names()
    return {_city(Station(code, label[code])) for code in IRYO_CODES if code in label}


def page_problem(text: str, origin: Station, destination: Station, day: date) -> str | None:
    plain = normalise(text)
    adults = re.search(r"\b(\d+) adultos?\b", plain)
    if adults and adults[1] != "1":
        return f"La página es para {adults[1]} adultos. Cópiala con 1 adulto."
    if "viaje de vuelta" in plain:
        return "La página tiene ida y vuelta. Copia la que abre este comando, que es solo de ida."
    found = page_dates(text)
    if len(found) > 1:
        return "La página tiene varias fechas. Copia la que abre este comando."
    if found and (day.day, day.month) not in found:
        copied_day, copied_month = min(found)
        return f"Has copiado el {copied_day} {MONTHS[copied_month - 1][:3]}. Necesito el {day_text(day)}."
    words = CITY_WORDS.findall(plain)
    cities = _cities()
    seen = [city for city in map(CITY_ALIASES.get, words, words) if city in cities]
    wanted = [_city(origin), _city(destination)]
    if seen and not set(wanted) <= set(seen):
        return "La página es de otra ruta."
    if seen and seen.index(wanted[0]) > seen.index(wanted[1]):
        return "Has copiado el sentido contrario."
    return None


def page_dates(text: str) -> set[tuple[int, int]]:
    words = {name: n for n, month in enumerate(MONTHS, 1) for name in (month, month[:3])}
    dates = [(int(d), words[m]) for d, m in re.findall(r"\b(\d{1,2}) ([a-z]+)\b", normalise(text)) if m in words]
    return set(dates)


def read_clipboard() -> str:
    commands = {"darwin": [["pbpaste"]], "win32": [["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"]]}
    for command in commands.get(sys.platform, [["wl-paste", "-n"], ["xclip", "-selection", "clipboard", "-o"]]):
        try:
            return subprocess.run(command, capture_output=True, check=True, timeout=10).stdout.decode("utf-8", "replace")
        except (OSError, subprocess.SubprocessError):
            continue
    raise UsageError("No se puede leer el portapapeles. Escribe el tren a mano.")
