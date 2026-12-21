import json
import re
from datetime import date
from html.parser import HTMLParser
from pathlib import Path

import pytest

from trenes import checkout
from trenes.checkout import Iryo, Leg, Order

FOLDER = Path(__file__).parent.parent / "fixtures" / "checkout" / "iryo"
PATH = "return location.pathname;"
PAYMENT_FIELDS = re.compile(r"adyen|holderName|cardNumber|expirationDate|securityCode|payment-list|ilsa-payment-payment-button")
STEPS = [("/es/booking/travels", "travels"), ("/es/booking/travels", "picker"), ("/es/booking/addons", "addons"),
         ("/es/booking/passengers", "passengers"), ("/es/booking/seating", "seating"),
         ("/es/booking/payment", "payment")]
ADVANCE = ("next()?.click()", "next().click()", "card.parentElement", "bundle--selectable")
ANA = {"name": "Ana", "surname": "Prueba Ejemplo", "email": "ana@example.com", "phone": "+34600111222",
       "document_type": "dni", "document": "12345678Z"}
LUIS = {"name": "Luis", "surname": "Ensayo Muestra", "email": "luis@example.com", "phone": "+34600111333",
        "document_type": "dni", "document": "87654321X"}
LEG = Leg("iryo", date(2027, 2, 9), "07:45", "09:39", "Inicial")


class Dom(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.items = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.items.append({"tag": tag, **{key: value or "" for key, value in attrs}, "text": ""})

    def handle_data(self, data):
        if data.strip():
            self.items[-1]["text"] += data.strip()

    def has(self, attribute, value):
        return any(item.get(attribute) == value for item in self.items)

    def has_match(self, attribute, pattern):
        return any(re.search(pattern, item.get(attribute, "")) for item in self.items)

    def button(self, pattern):
        return any(item["tag"] == "button" and re.fullmatch(pattern, item["text"], re.I) for item in self.items)


class Pages:
    def __init__(self, steps, edits=()):
        self.steps, self.edits = steps, dict(edits)
        self.index, self.scripts, self.problems = 0, [], []
        self.dom = self.load()

    def load(self):
        name = self.steps[self.index][1]
        html = (FOLDER / f"{name}.html").read_text()
        for old, new in self.edits.get(name, []):
            assert old in html
            html = html.replace(old, new)
        return Dom(html)

    @property
    def path(self):
        return self.steps[self.index][0]

    def check(self, script):
        body = script.removeprefix(checkout.IRYO)
        found = []
        for name in re.findall(r'"((?:ilsa|input)-[\w-]+)": ', body):
            if not self.dom.has("id", name):
                found.append(name)
        for side, word in re.findall(r'addon\("(\w+)", "([^"]+)"\)', body):
            if not (self.dom.has_match("data-qa", rf"^button-add{side}bound\d") and self.dom.has_match("text", word)):
                found.append(f"addon {word}")
        for name in re.findall(r'"id": "([^"]+)", "label"', body):
            if not self.dom.has("data-qa", f"{name}-button"):
                found.append(name)
        for name in re.findall(r"qa\('([^']+)'\)", body):
            if not self.dom.has("data-qa", name):
                found.append(name)
        for name in re.findall(r"getElementById\('([^']+)'\)", body):
            if not self.dom.has("id", name):
                found.append(name)
        if 'button[aria-label^="Asiento "]' in body and not self.dom.has_match("aria-label", r"^Asiento \d+[A-D]$"):
            found.append("seat")
        if "next()" in body and not self.dom.button(r"CONTINUAR|IR A PAGO"):
            found.append("next")
        cell = re.search(r'select-travel-(\w+)Schedule-cell\\?"\]\[data-qa\*=\\?"_(\w+)-\\?"\]'
                         r'\[data-qa\$=\\?"-([\d:]+)\\?"\]', body)
        if cell and not self.dom.has_match("data-qa", rf"^select-travel-{cell[1]}Schedule-cell.*_{cell[2]}-.*-{cell[3]}$"):
            found.append("cell")
        card = re.search(r'ilsa-travel-type-picker_"\]\[data-qa\$="-([\d:]+)"', body)
        if card and not self.dom.has_match("data-qa", rf"^ilsa-travel-type-picker_.*-{card[1]}$"):
            found.append("picker")
        return found

    def ask(self, script):
        if script == PATH:
            return self.path
        self.scripts.append(script)
        found = self.check(script)
        if found and script.removeprefix(checkout.IRYO).lstrip().startswith("return !!"):
            return False
        self.problems.extend(found)
        if "document.title" in script:
            return False
        if "ilsa-travel-summary')?.innerText" in script:
            return " ".join(item["text"] for item in self.dom.items if item.get("data-qa") == "ilsa-travel-summary")
        if "priceNumber" in script:
            return "18,10 €"
        if "filter(([id, value]) => !put(id, value))" in script:
            ids = json.loads(re.search(r"Object\.entries\((\{.*?\})\)", script).group(1))
            return [name for name in ids if not self.dom.has("id", name)]
        if any(mark in script for mark in ADVANCE) and self.index < len(self.steps) - 1:
            self.index += 1
            self.dom = self.load()
        return True


def play(pages, travellers=(ANA,), cents=1810, legs=None, discounts=(), kids=(), extras=None, seat=None):
    said, clock = [], iter(range(10**6))
    order = Order(list(travellers), cents, [], extras or {}, legs=legs or {"out": LEG}, discounts=list(discounts), kids=list(kids), seat=seat)
    done = Iryo(pages, order, said.append, lambda seconds: None, lambda: next(clock)).run()
    return done, said


def test_every_iryo_fixture_is_used():
    used = {name for _, name in STEPS} | {"passengers-2", "picker-back", "seating-round", "payment-round", "passengers-family", "passengers-kids", "addons-infinita", "seating-seats"}
    assert used == {path.stem for path in FOLDER.glob("*.html")}


def test_iryo_walks_from_the_train_to_the_payment_page():
    pages = Pages(STEPS)
    done, said = play(pages)
    assert done and pages.path == "/es/booking/payment"
    assert pages.problems == []
    assert said[-1].startswith("Ya estás en el pago de Iryo")
    assert not any(PAYMENT_FIELDS.search(script) for script in pages.scripts)


def test_iryo_fills_the_form_of_each_traveller_in_the_two_adult_page():
    pages = Pages([*STEPS[:3], ("/es/booking/passengers", "passengers-2"), *STEPS[4:]])
    done, said = play(pages, (ANA, LUIS), 3620)
    assert done and pages.problems == []
    assert any('"ilsa-passenger-1-documentNumber": "87654321X"' in script for script in pages.scripts)


def test_iryo_picks_the_outbound_and_the_return_train():
    back = Leg("iryo", date(2027, 2, 11), "16:12", "18:08", "Inicial")
    steps = [STEPS[0], STEPS[1], ("/es/booking/travels", "picker-back"), ("/es/booking/travels", "picker-back"), *STEPS[2:4],
             ("/es/booking/seating", "seating-round"), ("/es/booking/payment", "payment-round")]
    pages = Pages(steps)
    done, said = play(pages, cents=3625, legs={"out": LEG, "back": back})
    assert done and pages.problems == [] and pages.path == "/es/booking/payment"
    assert any("select-travel-inSchedule-cell" in script and "-16:12" in script for script in pages.scripts)


def test_iryo_fills_the_family_card_and_the_region_of_each_traveller():
    pages = Pages([*STEPS[:3], ("/es/booking/passengers", "passengers-family"), *STEPS[4:]])
    people = [{**ANA, "card_number": "12345678", "region": "Madrid", "birth": "1985-01-01"},
              {**LUIS, "card_number": "87654321", "region": "Cataluña"}]
    done, said = play(pages, people, 2896, discounts=["familia-general", "familia-general"])
    assert done and pages.problems == []
    fill = next(script for script in pages.scripts if "ilsa-passenger-1-FAMdiscountCardId" in script)
    assert '"ilsa-passenger-0-FAMdiscountCardId": "12345678"' in fill
    assert '"ilsa-passenger-0-birthDate": "01/01/1985"' in fill
    assert '"label": "Comunidad de Madrid"' in fill and f'"label": {json.dumps("Cataluña")}' in fill


def test_iryo_adds_the_pet_on_the_addons_page():
    pages = Pages([STEPS[0], STEPS[1], ("/es/booking/addons", "addons-infinita"), *STEPS[3:]])
    extras = {"out": [{"name": "Mascota", "covers": ["mascota"], "units": 1, "cents": 1000},
                      {"name": "Maleta grande", "covers": ["maleta"], "units": 1, "cents": 1000}]}
    done, said = play(pages, extras=extras, cents=3810)
    assert done and pages.problems == []
    assert "He añadido: Mascota, Maleta grande." in said


def test_iryo_picks_a_seat_on_the_seat_map():
    pages = Pages([*STEPS[:4], ("/es/booking/seating", "seating-seats"), STEPS[5]])
    extras = {"out": [{"name": "Selección de asiento", "covers": ["asiento"], "units": 1, "cents": 500}]}
    done, said = play(pages, extras=extras, cents=2310, seat="ventana")
    assert done and pages.problems == []
    assert "He elegido un asiento de ventana." in said


def test_iryo_fills_a_child_and_a_baby():
    pages = Pages([*STEPS[:3], ("/es/booking/passengers", "passengers-kids"), *STEPS[4:]])
    kids = [{"name": "Nora", "surname": "Prueba Ejemplo", "group": "child", "birth": "15/03/2020"},
            {"name": "Bruno", "surname": "Prueba Ejemplo", "group": "baby", "birth": "01/06/2025",
             "document_type": "dni", "document": "11223344B"}]
    done, said = play(pages, kids=kids, cents=3620)
    assert done and pages.problems == []
    fill = next(script for script in pages.scripts if "ilsa-passenger-1-name" in script)
    assert '"ilsa-passenger-1-birthDate": "15/03/2020"' in fill and '"ilsa-passenger-2-documentNumber": "11223344B"' in fill
    assert '"id": "ilsa-passenger-1-documentType", "label": "Menor no documentado"' in fill
    assert f'"id": "ilsa-passenger-2-documentType", "label": {json.dumps("NIF Español")}' in fill
    assert not any("ATENCIÓN" in line for line in said)


@pytest.mark.parametrize("step, old, new", [
    ("passengers", 'id="ilsa-purchaser-email"', 'id="other"'),
    ("seating", ">IR A PAGO<", ">SEGUIR<"),
    ("addons", ">CONTINUAR<", ">SEGUIR<"),
    ("travels", "-07:45", "-07:46"),
])
def test_iryo_stops_when_a_page_changes(monkeypatch, step, old, new):
    monkeypatch.setattr(checkout, "USER_SECONDS", 200)
    pages = Pages(STEPS, {step: [(old, new)]})
    done, said = play(pages)
    assert [name for _, name in STEPS].index(step) == pages.index
    assert "La página no es la que esperaba." in " ".join(said)
