import asyncio
import base64
import json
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
        self._loop = None
        self._driver = None
        self._last = 0.0

    def __enter__(self) -> "Browser":
        return self

    def __exit__(self, *exc: object) -> None:
        if self._loop is None:
            return
        if self._driver:
            try:
                self._loop.run_until_complete(self._stop())
            except Exception:
                pass
            self._driver = None
        self._loop.close()
        self._loop = None

    async def _stop(self) -> None:
        process = self._driver._process
        self._driver.stop()
        others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        await asyncio.wait_for(asyncio.gather(*others, return_exceptions=True), 5)
        if process:
            await asyncio.wait_for(process.wait(), 5)

    def _run(self, job):
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
        return self._loop.run_until_complete(job)

    async def _start(self):
        if self._driver is None:
            import nodriver

            try:
                self._driver = await nodriver.start(headless=True)
            except Exception:
                raise UpstreamError("Para buscar en Ouigo hace falta Google Chrome. Chrome no ha arrancado.") from None
        return self._driver

    def fetch(self, url: str) -> dict:
        wait = SPACING - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()
        return self._run(self._fetch(url))

    async def _fetch(self, url: str) -> dict:
        from nodriver import cdp

        driver = await self._start()
        tab, posts, answers, refused = None, set(), [], []
        done = asyncio.Event()

        def sent(event):
            if "/api/Sale/journeysearch" in event.request.url and event.request.method == "POST":
                posts.add(event.request_id)

        def received(event):
            if event.type_ == cdp.network.ResourceType.DOCUMENT and event.response.status in (403, 429, 503):
                refused.append(event.response.status)
                done.set()
            elif event.request_id in posts:
                if event.response.status in (401, 403, 429):
                    refused.append(event.response.status)
                    done.set()
                elif event.response.status == 200:
                    answers.append(event.request_id)

        def finished(event):
            if event.request_id in answers:
                done.set()

        try:
            tab = await driver.get("about:blank", new_tab=True)
            tab.add_handler(cdp.network.RequestWillBeSent, sent)
            tab.add_handler(cdp.network.ResponseReceived, received)
            tab.add_handler(cdp.network.LoadingFinished, finished)
            await tab.send(cdp.network.enable())
            await tab.send(cdp.page.navigate(url))
            try:
                await asyncio.wait_for(done.wait(), WAIT_SECONDS)
            except TimeoutError:
                pass
            if refused:
                raise BlockedError(f"Ouigo ha rechazado la consulta ({refused[0]}). Espera antes de volver a intentarlo.")
            if not done.is_set():
                raise UpstreamError("Ouigo no ha respondido a tiempo.")
            body, encoded = await tab.send(cdp.network.get_response_body(answers[0]))
            return json.loads(base64.b64decode(body) if encoded else body)
        except TrenesError:
            raise
        except ValueError:
            raise ApiChangedError("La respuesta de Ouigo tiene un formato inesperado.") from None
        except Exception as err:
            raise UpstreamError(f"Ha fallado la página de Ouigo ({type(err).__name__}).") from None
        finally:
            if tab:
                try:
                    await tab.close()
                except Exception:
                    self._driver = None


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
