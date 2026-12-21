import asyncio
import json
from datetime import date

import pytest

from trenes.browser import Session
from trenes.core.errors import BlockedError
from trenes.core.stations import resolve
from trenes.operators import iryo


def run(job):
    return asyncio.run(job)


@pytest.fixture
def session(tmp_path):
    page = Session("Iryo", iryo.API, tmp_path)
    page.loads, page.posts, page.answers = [], [], []

    async def load(url):
        page.loads.append(url)
        page._template = {"url": "https://api.test", "headers": {}, "body": {"token": "t", "travels": []}}
        return {"from": "page"}

    async def post(changes):
        page.posts.append({**page._template["body"], **changes})
        return page.answers.pop(0)

    page._load, page._post = load, post
    return page


def test_first_search_loads_the_page_and_later_ones_only_ask_the_api(session):
    session.answers = [(200, json.dumps({"from": "api"}))]
    assert run(session._ask("one", {})) == {"from": "page"}
    assert run(session._ask("two", {"travels": [1]})) == {"from": "api"}
    assert session.loads == ["one"] and session.posts == [{"token": "t", "travels": [1]}]


def test_a_refused_search_is_a_block(session):
    session.answers = [(429, "")]
    run(session._ask("one", {}))
    with pytest.raises(BlockedError):
        run(session._ask("two", {}))


def test_an_old_page_token_loads_the_page_again(session):
    session.answers = [(401, "")]
    run(session._ask("one", {}))
    assert run(session._ask("two", {})) == {"from": "page"}
    assert session.loads == ["one", "two"]


def test_iryo_request_names_the_trip():
    request = iryo.request(resolve("60000"), resolve("71801"), date(2027, 2, 5), 2)
    assert request["travels"] == [{"origin": "60000", "destination": "71801", "direction": "outbound",
                                   "departure": "2027-02-05"}]
    assert [p["id"] for p in request["passengers"]] == ["passenger_1", "passenger_2"]
