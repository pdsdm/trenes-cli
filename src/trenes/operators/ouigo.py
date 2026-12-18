from datetime import date, datetime, timezone
from urllib.parse import urlencode

from ..browser import Browser
from ..discounts import CARDS
from ..errors import ApiChangedError, TrenesError
from ..models import Fare, SearchResult, Train
from ..stations import Station, ouigo_serves

BASE = "https://ventas.ouigo.com/es-ES/_deeplink/journey-search"
API = "/api/Sale/journeysearch"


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


def browser() -> Browser:
    return Browser("Ouigo", API)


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
