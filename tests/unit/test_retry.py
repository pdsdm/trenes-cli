from datetime import date

import httpx
import pytest

from trenes.core.errors import BlockedError, UpstreamError
from trenes.core.stations import resolve
from trenes.operators import ouigo, renfe, renfe_legacy, retry

MADRID, BARCELONA = resolve("Madrid"), resolve("Barcelona")
DAY = date(2027, 2, 5)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    for module in (renfe, ouigo, renfe_legacy):
        monkeypatch.setattr(module.time, "sleep", lambda _: None)


def flaky(first, then):
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) <= first[1]:
            if isinstance(first[0], Exception):
                raise first[0]
            return httpx.Response(first[0])
        return then

    return httpx.MockTransport(handler), calls


def test_backoff_is_short_and_bounded():
    assert [retry.delay(n) for n in range(5)] == [0.4, 1.2, 1.2, 1.2, 1.2]


def test_renfe_retries_a_timeout_then_succeeds():
    transport, calls = flaky((httpx.ReadTimeout("slow"), 1), httpx.Response(200, json={"ok": 1}))
    assert renfe.Client(transport).request("GET", "https://x.test/a", {}) == {"ok": 1}
    assert len(calls) == 2


def test_renfe_gives_up_after_the_attempts():
    transport, calls = flaky((httpx.ReadTimeout("slow"), 99), httpx.Response(200, json={}))
    with pytest.raises(UpstreamError, match="a tiempo"):
        renfe.Client(transport).request("GET", "https://x.test/a", {})
    assert len(calls) == retry.ATTEMPTS


def test_renfe_does_not_retry_a_rejection():
    transport, calls = flaky((429, 99), httpx.Response(200, json={}))
    with pytest.raises(BlockedError):
        renfe.Client(transport).request("GET", "https://x.test/a", {})
    assert len(calls) == 1


def test_renfe_retries_a_server_error():
    transport, calls = flaky((502, 1), httpx.Response(200, json={"ok": 1}))
    assert renfe.Client(transport).request("GET", "https://x.test/a", {}) == {"ok": 1}
    assert len(calls) == 2


def test_ouigo_retries_a_timeout_then_succeeds():
    transport, calls = flaky((httpx.ConnectTimeout("slow"), 1), httpx.Response(200, json={"ok": 1}))
    with ouigo.Client(transport) as client:
        assert client._send("GET", "https://x.test/a").json() == {"ok": 1}
    assert len(calls) == 2


def test_ouigo_does_not_retry_a_rejection():
    transport, calls = flaky((403, 99), httpx.Response(200, json={}))
    with ouigo.Client(transport) as client, pytest.raises(BlockedError):
        client._send("GET", "https://x.test/a")
    assert len(calls) == 1


def test_legacy_retries_a_timeout_then_gives_up_with_the_timeout_message():
    transport, calls = flaky((httpx.ReadTimeout("slow"), 99), httpx.Response(200))
    with pytest.raises(UpstreamError, match="a tiempo"):
        renfe_legacy.search(MADRID, BARCELONA, DAY, 1, transport)
    assert len(calls) == retry.ATTEMPTS


def test_legacy_does_not_retry_a_rejection():
    transport, calls = flaky((429, 99), httpx.Response(200))
    with pytest.raises(BlockedError):
        renfe_legacy.search(MADRID, BARCELONA, DAY, 1, transport)
    assert len(calls) == 1
