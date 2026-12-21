from datetime import date, datetime, timedelta, timezone

from trenes.core import discounts
from trenes.core.models import SearchResult, Train
from trenes.core.schedule import Window
from trenes.core.stations import Station
from trenes.storage import store

VALID_FOR = timedelta(hours=12)


def _saved() -> dict[str, dict]:
    oldest = datetime.now(timezone.utc) - VALID_FOR
    saved = store.read_json(store.home() / "iryo.json", {})
    return {k: v for k, v in saved.items() if datetime.fromisoformat(v["fetched_at"]) > oldest}


def _key(origin: Station, destination: Station, day: date) -> str:
    return f"{origin.code}:{destination.code}:{day.isoformat()}"


def save(origin: Station, destination: Station, day: date, trains: list[Train], adults: int = 1) -> None:
    rows = [t.to_dict() for t in trains]
    for row in rows:
        row["fares"] = [{**f, "total_cents": f["total_cents"] // adults} for f in row["fares"]]
    copy = {"fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "trains": rows}
    store.write_json(store.home() / "iryo.json", {**_saved(), _key(origin, destination, day): copy})


def find(origin: Station, destination: Station, day: date, window: Window, cards: list[str | None],
         children: int = 0) -> SearchResult | None:
    copy = _saved().get(_key(origin, destination, day))
    if not copy:
        return None
    now = datetime.now(timezone.utc)
    trains = [t for t in map(Train.from_dict, copy["trains"]) if window.contains(t.leaves) and t.leaves > now]
    for train in trains:
        for fare in train.fares:
            fare.total_cents *= len(cards) + children
        train.estimated = len(cards) + children > 1
        discounts.estimate(train, cards, discounts.is_abroad(origin, destination), children)
    return SearchResult("iryo", day, "ok" if trains else "no_trains", trains, fetched_at=copy["fetched_at"])
