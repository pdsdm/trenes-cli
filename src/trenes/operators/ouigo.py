import re
import time
from datetime import date, datetime, timezone
from urllib.parse import urlencode, urljoin

import httpx

from trenes import __version__
from trenes.browser import Browser
from trenes.core.discounts import CARDS
from trenes.core.errors import ApiChangedError, BlockedError, TrenesError, UpstreamError
from trenes.core.models import Fare, Offer, SearchResult, Train
from trenes.core.stations import Station, ouigo_serves
from trenes.operators import retry

name = "ouigo"
needs_browser = False
BASE = "https://ventas.ouigo.com/es-ES/_deeplink/journey-search"
API = "/api/Sale/journeysearch"
LOGIN = "/api/Token/login"
SHOP = "https://ventas.ouigo.com/es-ES/"
SCRIPT = re.compile(r'src="(/?assets/index-[\w.-]+\.js)"')
SETTING = re.compile(r'VITE__(SALES_API_URL|API_USERNAME|API_PASSWORD):"([^"\\]+)"')
HOST = re.compile(r"https://[a-z0-9.-]+\.ouigo\.com")
SESSION_SECONDS = 3600
SPACING = 0.5
ATTEMPTS = retry.ATTEMPTS
EXTRAS = {"ADD_SM": ("asiento",), "ADD_SMXL": ("asiento-xl", "asiento"), "ADD_BAG": ("maleta",), "FLEX": ("cambios",),
          "MONEYBACK": ("reembolso",), "ANIMAL": ("mascota",), "OUIFUN": ("ouifun",)}
FLEX_AND_REFUND_CENTS = 1200


def offers(package: dict) -> list[Offer] | None:
    options = package.get("options")
    if options is None:
        return None
    adults = len(package.get("passengers") or []) or 1
    found = [Offer(o["name"].strip(" *"), EXTRAS[o["option_name"]], round(o["price"] * 100),
                   max(1, int(o["max_quantity"]) // adults), code=o.get("product_code"))
             for o in options if o.get("option_name") in EXTRAS and o.get("price") is not None]
    if sum(o.cents > 0 for o in found if o.covers in (("cambios",), ("reembolso",))) == 2:
        found.append(Offer("FLEX! + BILLETE REEMBOLSABLE", ("cambios", "reembolso"), FLEX_AND_REFUND_CENTS, approx=True,
                           code="ADD_FXMBP_GLOB"))
    return found


def link(origin: Station, destination: Station, day: date, back: date | None, travellers: list[dict],
         out_train: Train | None = None, back_train: Train | None = None, children: int = 0, babies: int = 0) -> str:
    query = {"origin": origin.code_for("ouigo"), "destination": destination.code_for("ouigo"),
             "outboundDate": day.isoformat()}
    if back:
        query["inboundDate"] = back.isoformat()
    for n, person in enumerate(travellers):
        query[f"passengers[{n}][type]"] = "A"
        card = CARDS.get(person.get("card") or "")
        if card and card.ouigo:
            query[f"passengers[{n}][card_type]"] = card.ouigo
            if person.get("card_number"):
                query[f"passengers[{n}][serial_number]"] = person["card_number"]
        if person.get("name") and person.get("surname"):
            query[f"passengers[{n}][first_name]"] = person["name"]
            query[f"passengers[{n}][last_name]"] = person["surname"]
    for n, kind in enumerate("C" * children + "B" * babies, len(travellers)):
        query[f"passengers[{n}][type]"] = kind
    for direction, train in (("outbound", out_train), ("inbound", back_train)):
        if train and train.service_id and train.cheapest:
            query[f"{direction}ServiceId"] = train.service_id
            query[f"{direction}ProductFamilyId"] = train.cheapest.family
    return f"{BASE}?{urlencode(query)}"


def parse(doc: dict, direction: str) -> list[Train]:
    trains = []
    try:
        for journey in doc.get(direction) or []:
            start, end = journey["departure_station"], journey["arrival_station"]
            segments = journey["segments"]
            fares = sorted((Fare(p["name"], round(p["price"] * 100), p["product_family_id"], offers(p))
                            for p in journey.get("packages") or [] if p.get("price") is not None),
                           key=lambda f: f.total_cents)
            trains.append(Train(
                "ouigo", "+".join(s["service_name"] for s in segments), "OUIGO", start["departure_timestamp"],
                end["arrival_timestamp"], start["name"], end["name"], len(segments) - 1,
                not journey.get("full") and bool(fares), fares, journey["id"]))
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ApiChangedError("La respuesta de Ouigo tiene un formato inesperado.") from None
    return sorted(trains, key=lambda t: t.leaves)


def browser() -> Browser:
    return Browser("Ouigo", API)


def search_request(origin: Station, destination: Station, day: date, back: date | None,
                   cards: list[str | None], children: int = 0, babies: int = 0) -> dict:
    codes = [CARDS[c].ouigo if c else None for c in cards]
    body = {
        "origin": origin.code_for("ouigo"), "destination": destination.code_for("ouigo"),
        "passengers": [{"type": "A", "disability_type": "NH",
                        "discount_cards": [{"code": code, "serial_number": ""}] if code else []} for code in codes]
        + [{"type": kind, "disability_type": "NH", "discount_cards": []} for kind in "C" * children + "B" * babies],
        "outbound_date": day.isoformat(), "with_ttt": False,
    }
    if back:
        body["inbound_date"] = back.isoformat()
    return body


class Client:
    def __init__(self, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(timeout=retry.TIMEOUT, transport=transport, http2=transport is None, follow_redirects=False,
                                  headers={"user-agent": f"trenes-cli/{__version__}", "accept-language": "es-ES"})
        self._browser: Browser | None = None
        self._host = ""
        self._headers: dict[str, str] | None = None
        self._expires = 0.0
        self._last = 0.0

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc: object) -> None:
        self._http.close()
        if self._browser:
            self._browser.__exit__(*exc)

    def _send(self, method: str, url: str, **kw) -> httpx.Response:
        for attempt in range(ATTEMPTS):
            last = attempt == ATTEMPTS - 1
            try:
                response = self._http.request(method, url, **kw)
            except httpx.TimeoutException:
                if last:
                    raise UpstreamError("Ouigo no ha respondido a tiempo.") from None
                time.sleep(retry.delay(attempt))
                continue
            except httpx.RequestError as err:
                if last:
                    raise UpstreamError(f"Ha fallado la conexión con Ouigo ({type(err).__name__}).") from None
                time.sleep(retry.delay(attempt))
                continue
            html = method == "POST" and "html" in response.headers.get("content-type", "").lower()
            refused = response.status_code in (403, 429, 503) or 300 <= response.status_code < 400
            if refused or response.status_code == 401 and url.endswith(API) or html and response.status_code == 200:
                raise BlockedError(f"Ouigo ha rechazado la consulta ({response.status_code}). "
                                   "Espera antes de volver a intentarlo.")
            if response.status_code >= 500:
                if last:
                    raise UpstreamError(f"Ouigo tiene un error en su servidor ({response.status_code}).")
                time.sleep(retry.delay(attempt))
                continue
            if response.status_code != 200:
                raise ApiChangedError(f"Ouigo no acepta la consulta ({response.status_code}).")
            return response
        raise AssertionError

    def _json(self, response: httpx.Response) -> dict:
        try:
            doc = response.json()
        except ValueError:
            doc = None
        if not isinstance(doc, dict):
            raise ApiChangedError("La respuesta de Ouigo tiene un formato inesperado.")
        return doc

    def _session(self) -> dict[str, str]:
        if self._headers and time.monotonic() < self._expires:
            return self._headers
        script = SCRIPT.search(self._send("GET", SHOP).text)
        settings = dict(SETTING.findall(self._send("GET", urljoin(SHOP, "/" + script[1].lstrip("/"))).text)
                        ) if script else {}
        if len(settings) != 3 or not HOST.fullmatch(settings["SALES_API_URL"]):
            raise ApiChangedError("La web de Ouigo tiene un formato inesperado.")
        self._host = settings["SALES_API_URL"]
        token = self._json(self._send("POST", self._host + LOGIN, json={
            "username": settings["API_USERNAME"], "password": settings["API_PASSWORD"]})).get("token")
        if not isinstance(token, str) or not token:
            raise ApiChangedError("La sesión de Ouigo tiene un formato inesperado.")
        self._headers = {"authorization": f"Bearer {token}", "content-language": "es-ES"}
        self._expires = time.monotonic() + SESSION_SECONDS
        return self._headers

    def _ask(self, body: dict) -> dict:
        headers = self._session()
        wait = SPACING - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()
        doc = self._json(self._send("POST", self._host + API, json=body, headers=headers))
        if "outbound" not in doc:
            raise ApiChangedError("La respuesta de Ouigo tiene un formato inesperado.")
        return doc

    def search(self, origin: Station, destination: Station, day: date, back: date | None,
               cards: list[str | None], children: int = 0, babies: int = 0) -> dict:
        if self._browser is None:
            try:
                return self._ask(search_request(origin, destination, day, back, cards, children, babies))
            except ApiChangedError:
                self._browser = browser()
        return self._browser.fetch(link(origin, destination, day, back, [{"card": c} for c in cards], None, None,
                                        children, babies))


def search(client: Client, origin: Station, destination: Station, day: date, back: date | None,
           cards: list[str | None], children: int = 0, babies: int = 0) -> list[SearchResult]:
    days = [day] + ([back] if back else [])
    if not ouigo_serves(origin, destination):
        return [SearchResult("ouigo", d, "not_served", message="Ouigo no hace esta ruta.") for d in days]
    try:
        doc = client.search(origin, destination, day, back, cards, children, babies)
        lists = [parse(doc, "outbound")] + ([parse(doc, "inbound")] if back else [])
    except TrenesError as err:
        return [SearchResult("ouigo", d, err.kind, message=err.message) for d in days]
    now = datetime.now(timezone.utc)
    results = []
    for d, trains in zip(days, lists):
        trains = [t for t in trains if t.leaves > now and t.leaves.date() == d]
        for train in trains:
            train.fetched_at = now.isoformat(timespec="seconds")
        results.append(SearchResult("ouigo", d, "ok" if trains else "no_trains", trains))
    return results
