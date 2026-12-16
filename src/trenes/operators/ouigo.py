import time
from datetime import date, datetime, timezone
from urllib.parse import urlencode

from ..discounts import CARDS
from ..errors import ApiChangedError, BlockedError, TrenesError, UpstreamError
from ..models import Fare, SearchResult, Train
from ..stations import Station, ouigo_serves

BASE = "https://ventas.ouigo.com/es-ES/_deeplink/journey-search"
WAIT_SECONDS = 25
SPACING = 2.0


def link(origin: Station, destination: Station, day: date, back: date | None, travellers: list[dict],
         out_train: Train | None = None, back_train: Train | None = None) -> str:
    query = {"origin": origin.code_for("ouigo"), "destination": destination.code_for("ouigo"),
             "outboundDate": day.isoformat()}
    if back:
        query["inboundDate"] = back.isoformat()
    for n, person in enumerate(travellers):
        query[f"passengers[{n}][type]"] = "A"
        card = CARDS.get(person.get("card") or "")
        if card and card.ouigo:
            query[f"passengers[{n}][card_type]"] = card.ouigo
        if person.get("name") and person.get("surname"):
            query[f"passengers[{n}][first_name]"] = person["name"]
            query[f"passengers[{n}][last_name]"] = person["surname"]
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
            fares = sorted((Fare(p["name"], round(p["price"] * 100), p["product_family_id"])
                            for p in journey.get("packages") or [] if p.get("price") is not None),
                           key=lambda f: f.total_cents)
            trains.append(Train(
                "ouigo", "+".join(s["service_name"] for s in segments), "OUIGO", start["departure_timestamp"],
                end["arrival_timestamp"], start["name"], end["name"], len(segments) - 1,
                not journey.get("full") and bool(fares), fares, journey["id"]))
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ApiChangedError("La respuesta de Ouigo tiene un formato inesperado.") from None
    return sorted(trains, key=lambda t: t.leaves)


class Browser:
    def __init__(self):
        self._playwright = None
        self._browser = None
        self._last = 0.0

    def __enter__(self) -> "Browser":
        return self

    def __exit__(self, *exc: object) -> None:
        if self._browser:
            self._browser.close()
        if self._playwright:
            self._playwright.stop()

    def _start(self):
        if self._browser is None:
            from playwright.sync_api import Error, sync_playwright

            self._playwright = sync_playwright().start()
            try:
                self._browser = self._playwright.chromium.launch(channel="chrome", headless=True)
            except Error:
                raise UpstreamError("Para buscar en Ouigo hace falta Google Chrome. Chrome no ha arrancado.") from None
        return self._browser

    def fetch(self, url: str) -> dict:
        from playwright.sync_api import Error

        browser = self._start()
        wait = SPACING - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()
        page, answers, refused = None, [], []

        def listen(response):
            if response.request.is_navigation_request() and response.status in (403, 429, 503):
                refused.append(response.status)
            elif "/api/Sale/journeysearch" in response.url and response.request.method == "POST":
                if response.status in (401, 403, 429):
                    refused.append(response.status)
                elif response.status == 200:
                    answers.append(response)

        try:
            page = browser.new_page()
            page.on("response", listen)
            page.goto(url, wait_until="domcontentloaded", timeout=WAIT_SECONDS * 1000)
            end = time.monotonic() + WAIT_SECONDS
            while not answers and not refused and time.monotonic() < end:
                page.wait_for_timeout(200)
            if refused:
                raise BlockedError(f"Ouigo ha rechazado la consulta ({refused[0]}). Espera antes de volver a intentarlo.")
            if not answers:
                raise UpstreamError("Ouigo no ha respondido a tiempo.")
            return answers[0].json()
        except Error as err:
            raise UpstreamError(f"Ha fallado la página de Ouigo ({type(err).__name__}).") from None
        finally:
            if page:
                try:
                    page.close()
                except Error:
                    self._browser = None


def search(browser: Browser, origin: Station, destination: Station, day: date, back: date | None,
           cards: list[str | None]) -> list[SearchResult]:
    days = [day] + ([back] if back else [])
    if not ouigo_serves(origin, destination):
        return [SearchResult("ouigo", d, "not_served", message="Ouigo no hace esta ruta.") for d in days]
    try:
        doc = browser.fetch(link(origin, destination, day, back, [{"card": c} for c in cards]))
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
