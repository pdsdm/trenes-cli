import webbrowser

import pytest

from trenes.cli import common
from trenes.cli import iryo as iryo_cli
from trenes.planning import planner
from trenes.storage import quota


@pytest.fixture(autouse=True)
def small_iryo_limit(monkeypatch):
    monkeypatch.setattr(quota, "LIMIT", 12)


@pytest.fixture
def opened(market, monkeypatch):
    urls = []
    monkeypatch.setattr(webbrowser, "open", lambda url: urls.append(url) or True)
    monkeypatch.setattr(common, "need_terminal", lambda command: None)
    return urls


class Nothing:
    def __enter__(self):
        return self

    def __exit__(self, *error):
        pass

    def close(self):
        pass


@pytest.fixture
def offline_clients(monkeypatch):
    monkeypatch.setattr(planner.renfe, "Client", Nothing)
    monkeypatch.setattr(planner.ouigo, "Client", Nothing)
    monkeypatch.setattr(planner.iryo, "browser", Nothing)


@pytest.fixture
def iryo_clipboard(monkeypatch):
    state = {"answers": [], "opened": []}
    monkeypatch.setattr(common, "need_terminal", lambda command: None)
    monkeypatch.setattr(iryo_cli, "clipboard", lambda: "")
    monkeypatch.setattr(iryo_cli, "iryo_answer", lambda seen: (state["answers"].pop(0), ""))
    monkeypatch.setattr(webbrowser, "open", lambda url: state["opened"].append(url) or True)
    return state
