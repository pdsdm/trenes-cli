import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import pytest

from trenes.core.errors import TrenesError, UsageError
from trenes.storage import history

DAY = date(2027, 2, 5)
SEEN = datetime(2027, 1, 20, 9, 0, tzinfo=timezone.utc)
KEY = "ouigo:1900:2027-02-05T19:00"


@pytest.fixture
def plan(train):
    def make(cents=5000, seen=SEEN, cards=(None,), back=None, day=DAY, operator="ouigo", available=True):
        def raw(when, price):
            item = train(operator, when, "19:00", "22:00", price, available)
            item.fetched_at = seen.isoformat() if seen else None
            return item.to_dict()
        out = raw(day, cents)
        returning = [raw(day + timedelta(days=2), back)] if back else []
        keys = {"out": out["key"], **({"back": returning[0]["key"]} if back else {})}
        return {"origin": "60000", "destination": "71801", "adults": len(cards), "cards": list(cards),
                "trips": [{"n": 1, "skip": False, "trains": {"out": [out], "back": returning},
                           "bookings": [{"state": "planned", "trains": keys}]}]}
    return make


def test_records_once_per_observation_and_swaps_the_return(plan, home):
    doc = plan(back=4000)
    assert history.record_plan(doc) == 2
    assert history.record_plan(doc) == 0
    assert history.record_plan(plan(back=4000, seen=SEEN + timedelta(hours=1))) == 2
    assert (home / "history.db").stat().st_mode & 0o777 == 0o600
    assert history.route_summary("60000", "71801", 1, [None])["ouigo"].lowest_cents == 5000
    assert history.route_summary("71801", "60000", 1, [None])["ouigo"].lowest_cents == 4000


def test_same_instant_in_another_zone_is_a_duplicate(plan):
    history.record_plan(plan())
    assert history.record_plan(plan(seen=SEEN.astimezone(timezone(timedelta(hours=5))))) == 0


def test_sold_out_trains_are_not_stored(plan, home):
    assert history.record_plan(plan(available=False)) == 0
    assert not (home / "history.db").exists()


def test_checked_at_is_used_without_fetched_at(plan):
    assert history.record_plan(plan(seen=None), SEEN) == 1
    assert history.series(KEY, 1, None) == [(SEEN, 5000)]


def test_series_keeps_time_order_and_parties_apart(plan):
    history.record_plan(plan(4500, SEEN + timedelta(days=1)))
    history.record_plan(plan(5000))
    history.record_plan(plan(9000, cards=("dorada", None)))
    history.record_plan(plan(10000, cards=(None, None)))
    assert history.series(KEY, 1, [None]) == [(SEEN, 5000), (SEEN + timedelta(days=1), 4500)]
    assert history.series(KEY, 2, [None, "dorada"]) == [(SEEN, 9000)]
    assert history.series(KEY, 2, None) == [(SEEN, 10000)]


def test_one_train_on_two_routes(plan):
    other = plan(2000)
    other["destination"] = "04040"
    history.record_plan(plan())
    history.record_plan(other)
    assert history.series(KEY, 1, None, "60000", "04040") == [(SEEN, 2000)]
    assert history.changes(plan())[0].current_cents == 5000


def test_changes(plan):
    for hours, cents in enumerate((5000, 4000, 6000, 6000)):
        history.record_plan(plan(cents, SEEN + timedelta(hours=hours), back=3000))
    out, back = history.changes(plan(back=3000))
    assert (out.trip, out.direction, out.key) == (1, "out", KEY)
    assert (out.first_cents, out.previous_cents, out.current_cents, out.lowest_cents) == (5000, 4000, 6000, 4000)
    assert (out.observations, out.first_seen) == (4, SEEN)
    assert back.direction == "back" and back.previous_cents is None


def test_changes_skip_unseen_paid_and_skipped(plan):
    assert history.changes(plan()) == []
    history.record_plan(plan())
    paid, skipped = plan(), plan()
    paid["trips"][0]["bookings"][0]["state"] = "paid"
    skipped["trips"][0]["skip"] = True
    assert history.changes(paid) == history.changes(skipped) == []


def test_route_summary_counts_each_train_once(plan):
    for hours in range(5):
        history.record_plan(plan(9000, SEEN + timedelta(hours=hours)))
    history.record_plan(plan(3000, day=DAY + timedelta(days=1)))
    history.record_plan(plan(4000, day=DAY + timedelta(days=60)))
    result = history.route_summary("60000", "71801", 1, [None])
    assert list(result) == ["ouigo"]
    ouigo = result["ouigo"]
    assert (ouigo.lowest_cents, ouigo.median_cents, ouigo.trains, ouigo.observations) == (3000, 4000, 3, 7)
    assert ouigo.buckets == [history.Bucket("15-30", 6000, 2, 6), history.Bucket("60+", 4000, 1, 1)]


@pytest.mark.parametrize("days,name", [(-1, None), (0, "0-3"), (3, "0-3"), (4, "4-7"), (7, "4-7"), (8, "8-14"),
                                       (14, "8-14"), (15, "15-30"), (30, "15-30"), (31, "31-60"), (60, "31-60"),
                                       (61, "60+")])
def test_bucket_edges(days, name):
    assert history._bucket(days) == name


def test_prune_keeps_the_given_day(plan):
    history.record_plan(plan(back=4000))
    assert history.prune(DAY) == 0
    assert history.prune(DAY + timedelta(days=1)) == 1
    assert history.series(KEY, 1, None) == []


def test_many_writers_create_and_fill_one_database(plan):
    docs = [plan(5000 + n, SEEN + timedelta(minutes=n)) for n in range(40)]
    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(history.record_plan, docs)) == 40
    assert len(history.series(KEY, 1, None)) == 40


def test_second_connection_waits_for_the_first(plan, home, monkeypatch):
    history.record_plan(plan())
    other = sqlite3.connect(home / "history.db", isolation_level=None, check_same_thread=False)
    other.execute("BEGIN IMMEDIATE")
    later = plan(seen=SEEN + timedelta(hours=1))
    with ThreadPoolExecutor(1) as pool:
        job = pool.submit(history.record_plan, later)
        with pytest.raises(TimeoutError):
            job.result(0.2)
        other.execute("COMMIT")
        assert job.result(5) == 1
    other.execute("BEGIN IMMEDIATE")
    monkeypatch.setattr(history, "BUSY_SECONDS", 0.05)
    with pytest.raises(TrenesError, match="Otro comando"):
        history.record_plan(plan(seen=SEEN + timedelta(hours=2)))
    other.close()


def test_corrupt_file_is_reported_and_kept(plan, home):
    (home / "history.db").write_bytes(b"basura" * 1000)
    with pytest.raises(UsageError, match="dañado"):
        history.record_plan(plan())
    assert (home / "history.db").read_bytes() == b"basura" * 1000


@pytest.mark.parametrize("version", [0, history.SCHEMA + 1])
def test_other_schema_is_reported_and_kept(plan, home, version):
    with sqlite3.connect(home / "history.db") as db:
        db.execute("CREATE TABLE prices (cents INTEGER)")
        db.execute("INSERT INTO prices VALUES (1)")
        db.execute(f"PRAGMA user_version = {version}")
    db.close()
    with pytest.raises(UsageError, match="otra versión"):
        history.record_plan(plan())
    with sqlite3.connect(home / "history.db") as db:
        assert db.execute("SELECT cents FROM prices").fetchall() == [(1,)]
    db.close()
