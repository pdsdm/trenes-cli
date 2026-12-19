import re

import pytest

from trenes import checkout
from trenes.checkout import Order, Ouigo, total_of

ANA = {"name": "Ana", "surname": "García", "email": "ana@example.com", "phone": "+34600000000"}
FLEX = {"name": "FLEX!", "covers": ["cambios"], "units": 1, "cents": 700, "code": "FLEX"}
BAG = {"name": "Maleta", "covers": ["maleta"], "units": 2, "cents": 1200, "code": "BAG"}
SEAT = {"name": "Asiento", "covers": ["asiento"], "units": 1, "cents": 400, "code": "SEAT"}


class Shop:
    def __init__(self, paths, text="06:40 Madrid 09:45 Barcelona Total 48€", user=(), broken=()):
        self.paths, self.text, self.user, self.broken = list(paths), text, set(user), broken
        self.scripts, self.bags = [], 0

    def ask(self, script):
        if "location.pathname" in script:
            path = self.paths[0]
            if any(word in path for word in self.user):
                self.paths.pop(0)
            return path
        self.scripts.append(script)
        if any(word in script for word in self.broken):
            return False
        if "Object.entries(values)" in script:
            return []
        if "return text()" in script:
            return self.text
        if "increment" in script:
            self.bags += 1
        if "reduce(" in script and "press(" not in script:
            return self.bags
        if "CONFIRMAR" in script or "skip-button'));" in script and "flexibility" not in script or \
                "press(byId('e2e_validate-button'))" in script:
            self.paths.pop(0)
        return True


ALL = ["/es-ES/contacts", "/es-ES/options/outbound", "/es-ES/seat-map/outbound/0", "/es-ES/basket", "/es-ES/payment"]


def run(shop, **order):
    said, clock = [], iter(range(10**6))
    data = {"travellers": [ANA], "total_cents": 4800, "times": ["06:40", "09:45"], **order}
    return Ouigo(shop, Order(**data), said.append, lambda seconds: None, lambda: next(clock)).run(), " ".join(said)


@pytest.mark.parametrize("text, cents", [("Total 29€", 2900), ("Total 5€ Total 1.029,5 €", 102950), ("29€", None)])
def test_total(text, cents):
    assert total_of(text) == cents


def test_the_cheapest_ticket_goes_to_the_payment_page():
    shop = Shop(ALL, user=("contacts",))
    done, said = run(shop)
    assert done and "acepta las condiciones" in said and "48,00" in said
    assert not any(re.search(r"cardNumber|cryptogram|submit-card|acknowledged", s) for s in shop.scripts)
    assert not any("e2e_options_FLEX" in s for s in shop.scripts)


def test_extras_are_added_and_the_seat_is_for_the_user():
    shop = Shop(ALL, user=("contacts", "seat-map"))
    done, said = run(shop, extras={"out": [FLEX, BAG, SEAT, {**BAG, "code": "FREE", "cents": 0}]})
    scripts = " ".join(shop.scripts)
    assert done and shop.bags == 2 and "Elige el asiento en Chrome" in said
    assert "e2e_options_FLEX_toggle" in scripts and "FREE" not in scripts and "SEAT" not in scripts


@pytest.mark.parametrize("text, reason", [("06:40 09:45 Total 60€", "esperaba 48,00"), ("07:40 10:45 Total 48€", "no coincide")])
def test_a_wrong_basket_is_not_confirmed(monkeypatch, text, reason):
    monkeypatch.setattr(checkout, "USER_SECONDS", 50)
    shop = Shop(ALL[3:], text)
    done, said = run(shop)
    assert not done and reason in said and not any("press(byId('e2e_validate-button'))" in s for s in shop.scripts)


def test_a_changed_page_is_left_to_the_user(monkeypatch):
    monkeypatch.setattr(checkout, "USER_SECONDS", 50)
    shop = Shop(ALL[1:], broken=("e2e_options_FLEX_toggle",))
    done, said = run(shop, extras={"out": [FLEX]})
    assert not done and "No encuentro el extra «FLEX!»" in said and "Sigue tú" in said
    assert shop.paths[0] == ALL[1]
