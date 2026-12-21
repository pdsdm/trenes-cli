import json
import re
from datetime import date
from html.parser import HTMLParser
from pathlib import Path

import pytest

from trenes import checkout
from trenes.checkout import OUIGO_CONTACT_NEXT, Leg, Order, Ouigo, Renfe

PAGES = Path(__file__).parent.parent / "fixtures" / "checkout"
PATH = "return location.pathname;"
PAYMENT_FIELDS = re.compile(r"cardHolder|cardNumber|expirationDate|cryptogram|submit-card|press\(pick\('payment-continue-button'\)\)")
ANA = {"name": "Ana", "surname": "García López", "email": "ana@example.com", "phone": "+34600000000",
       "document_type": "dni", "document": "00000000T"}
LEG = Leg("03063", date(2027, 2, 9), "06:27", "09:50", "Básico")

OUIGO = [("/es-ES/contacts", "contacts"), ("/es-ES/options/outbound", "options"),
         ("/es-ES/seat-map/outbound/0", "seat-map"), ("/es-ES/basket", "basket"), ("/es-ES/payment", "payment")]
OUIGO_NEXT = ("press(contactNext())", "'CONFIRMAR'", "press(byId('e2e_skip-button'))",
              "press(byId('e2e_validate-button'))")
RENFE = [("/coext/search", "search"), ("/coext/search/results/outbound", "results"),
         ("/coext/search/customize-travel", "customize-travel"), ("/coext/search/review-and-pay", "review-and-pay")]
RENFE_NEXT = ("press(button(/^Buscar billetes/))", "press(pick('buttonSummaryId'))", "press(pick('continuar-payment'))")

CALLS = re.compile(r"(!*)(byId|byName|pick|put|putPhone|tick)\('([^']+)'")
ATTRIBUTE = {"byId": "data-testid", "byName": "name", "tick": "name", "pick": "id", "put": "id", "putPhone": "id"}


class Dom(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.items, self.words = [], []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.items.append({"tag": tag, **{key: value or "" for key, value in attrs}, "text": ""})

    def handle_data(self, data):
        if data.strip():
            self.words.append(data.strip())
            self.items[-1]["text"] += data.strip()

    def has(self, attribute, value):
        return any(item.get(attribute) == value for item in self.items)

    def has_prefix(self, attribute, prefix):
        return any(item.get(attribute, "").startswith(prefix) for item in self.items)

    def buttons(self):
        return [item for item in self.items if item["tag"] == "button"]


class Pages:
    def __init__(self, steps, folder, advance, edits=()):
        self.steps, self.folder, self.advance, self.edits = steps, folder, advance, dict(edits)
        self.index, self.scripts, self.pressed = 0, [], []
        self.dom = self.load()

    def load(self):
        name = self.steps[self.index][1]
        html = (PAGES / self.folder / f"{name}.html").read_text()
        for old, new in self.edits.get(name, []):
            assert old in html
            html = html.replace(old, new)
        return Dom(html)

    @property
    def path(self):
        return self.steps[self.index][0]

    def missing(self, body):
        found = []
        for bangs, call, name in CALLS.findall(body):
            if len(bangs) != 1 and not self.dom.has(ATTRIBUTE[call], name):
                found.append(name)
        for name in re.findall(r"e\.id === '([^']+)'", body):
            if not self.dom.has("id", name):
                found.append(name)
        for prefix in re.findall(r"e\.id\.startsWith\('([^']+)'\)", body):
            if not self.dom.has_prefix("id", prefix):
                found.append(prefix)
        for prefix in re.findall(r'data-testid\^=\\?"([^"\\]+)\\?"', body):
            if not self.dom.has_prefix("data-testid", prefix):
                found.append(prefix)
        for pattern, flag in re.findall(r"button\(/((?:\\/|[^/])+)/(i?)\)", body):
            regex = re.compile(pattern, re.I if flag else 0)
            if not any(regex.search(b["text"]) or regex.search(b.get("aria-label", "")) for b in self.dom.buttons()):
                found.append(pattern)
        for text in re.findall(r"toUpperCase\(\) === '([^']+)'", body):
            if not any(b["text"].upper() == text for b in self.dom.buttons()):
                found.append(text)
        if "contactNext()" in body and not (self.dom.has("data-testid", "e2e_contact-form_submit-button")
                                            or any(b["text"].startswith(OUIGO_CONTACT_NEXT) for b in self.dom.buttons())):
            found.append(OUIGO_CONTACT_NEXT)
        if "putPhone('" in body and not self.dom.has("id", "rfDropdownSearchDSId"):
            found.append("rfDropdownSearchDSId")
        return found

    def ask(self, script):
        if script == PATH:
            return self.path
        script = script.removeprefix(checkout.DEEP)
        self.scripts.append(script)
        if "return text();" in script or "words(document.body)" in script:
            return " ".join(self.dom.words)
        if "'complete-')).length" in script:
            return sum(item.get("id", "").startswith("complete-") for item in self.dom.items)
        if "Object.entries(values)" in script:
            names = json.loads(re.search(r"const values = (\{.*?\});", script).group(1))
            return [name for name in names if not self.dom.has("name", name)]
        if "Object.entries(" in script:
            ids = json.loads(re.search(r"Object\.entries\((\{.*?\})\)", script).group(1))
            wrong = [name for name in ids if not self.dom.has("id", name)]
            phone = re.search(r"putPhone\('([^']+)'", script)
            if phone and not (self.dom.has("id", phone.group(1)) and self.dom.has("id", "rfDropdownSearchDSId")):
                wrong.append(phone.group(1))
            return wrong
        missing = self.missing(script)
        if "? [] : [" in script:
            return [] if not missing else ["document-number"]
        if "tariffs.find" in script:
            return self.tariff(script)
        if ".every(mark" in script:
            return self.train(script)
        if script.startswith("return !") and not script.startswith("return !!"):
            return True
        if missing:
            return False
        if "press(" in script and any(mark in script for mark in self.advance):
            self.pressed.append(script)
            if self.index < len(self.steps) - 1:
                self.index += 1
                self.dom = self.load()
        return True

    def train(self, script):
        marks = json.loads(re.search(r"(\[[^\]]*\])\.every\(mark", script).group(1))
        return any(item.get("id", "").startswith("result-") and all(mark in item["id"] for mark in marks)
                   for item in self.dom.items)

    def tariff(self, script):
        wanted = json.loads(re.search(r"name\(e\) === (\".*?\")", script).group(1))
        for item in self.dom.items:
            if re.match(r"tariff-\d+-button$", item.get("id", "")):
                label = re.sub(r" [\d.,]+\s*€$", "", re.sub(r"^[^:]*(tarifa |: )", "", item.get("aria-label", "")))
                if label == wanted:
                    return item["id"].split("-")[1]
        return None


def play(guide, pages):
    said, clock = [], iter(range(10**6))
    order = pages.order
    done = guide(pages, order, said.append, lambda seconds: None, lambda: next(clock)).run()
    return done, said


def ouigo(edits=()):
    pages = Pages(OUIGO, "ouigo", OUIGO_NEXT, edits)
    pages.order = Order([ANA], 4800, ["06:40", "09:45"])
    return pages


def renfe(edits=()):
    pages = Pages(RENFE, "renfe", RENFE_NEXT, edits)
    pages.order = Order([ANA], 3112, [], {}, legs={"out": LEG})
    return pages


def touched(pages):
    return [script for script in pages.scripts if PAYMENT_FIELDS.search(script)]


def test_every_fixture_is_used():
    used = {(folder, name) for folder, steps in (("ouigo", OUIGO), ("renfe", RENFE)) for _, name in steps}
    found = {(path.parent.name, path.stem) for path in PAGES.glob("*/*.html") if path.parent.name != "iryo"}
    assert used == found


def test_ouigo_walks_from_the_contacts_to_the_payment_page():
    pages = ouigo()
    done, said = play(Ouigo, pages)
    assert done and pages.path == "/es-ES/payment" and pages.index == len(OUIGO) - 1
    assert "He aceptado las condiciones de Ouigo y he confirmado los datos." in said
    assert "El carrito está bien: 48,00 €." in " ".join(said).replace("\xa0", " ")
    assert said[-1] == "Ya estás en la página de pago. Elige cómo pagar y paga tú en Chrome."
    assert touched(pages) == []


def test_renfe_walks_from_the_search_to_the_payment_page():
    pages = renfe()
    done, said = play(Renfe, pages)
    assert done and pages.path == "/coext/search/review-and-pay" and pages.index == len(RENFE) - 1
    assert "He elegido el tren de las 06:27 y la tarifa Básico." in said
    assert "He aceptado las condiciones de Renfe." in said
    assert said[-1] == "Elige cómo pagar y paga tú en Chrome."
    assert touched(pages) == []


def test_renfe_picks_the_train_of_the_plan_among_the_results():
    pages = renfe()
    play(Renfe, pages)
    assert any("|03063|" in script and "|2027-02-09T06:27|" in script for script in pages.scripts)
    other = renfe()
    other.order.legs = {"out": Leg("09999", date(2027, 2, 9), "06:27", "09:50", "Básico")}
    done, said = play(Renfe, other)
    assert other.index == 1 and "La página no es la que esperaba." in " ".join(said)


@pytest.mark.parametrize("guide, build, step, edit, text", [
    (Ouigo, ouigo, "contacts", ('name="customer.email"', 'name="customer.mail"'), "No he podido rellenar 1 dato."),
    (Ouigo, ouigo, "contacts", ('data-testid="e2e_contact-form_submit-button"', 'data-testid="other"'),
     "La página no es la que esperaba. Falta «customer.firstName», «e2e_contact-form_submit-button» en el paso «contacts»."),
    (Ouigo, ouigo, "options", ("<button>CONFIRMAR</button>", "<button>SEGUIR</button>"),
     "La página no es la que esperaba. Falta «main button» en el paso «outbound»."),
    (Ouigo, ouigo, "basket", ('data-testid="e2e_validate-button"', 'data-testid="other"'),
     "La página no es la que esperaba. Falta «e2e_validate-button» en el paso «basket»."),
    (Renfe, renfe, "search", ('<button id="radio-departure">', '<button id="radio">'),
     "La página no es la que esperaba. Falta «radio-departure» en el paso «search»."),
    (Renfe, renfe, "results", ('id="buttonSummaryId"', 'id="other"'), "La página no es la que esperaba. Falta «buttonSummaryId» en el paso «outbound»."),
    (Renfe, renfe, "customize-travel", ('id="continuar-payment"', 'id="other"'), "La página no es la que esperaba. Falta «continuar-payment» en el paso «customize-travel»."),
    (Renfe, renfe, "review-and-pay", ('id="first-surname"', 'id="surname"'), "La página no es la que esperaba. Falta «first-surname», «email» en el paso «review-and-pay»."),
])
def test_a_missing_field_stops_the_guide_at_that_step(monkeypatch, guide, build, step, edit, text):
    monkeypatch.setattr(checkout, "USER_SECONDS", 200)
    pages = build({step: [edit]})
    done, said = play(guide, pages)
    names = [name for _, name in pages.steps]
    assert names.index(step) == pages.index
    assert text in " ".join(said)
    assert touched(pages) == []
    assert not done or step == "review-and-pay"


def test_renfe_does_not_press_a_fare_that_is_already_selected():
    pages = renfe({"results": [('id="tariff-0-button"', 'id="tariff-0-button" aria-pressed="true"')]})
    done, _ = play(Renfe, pages)
    assert done
    assert any("aria-pressed" in script and "tariffs.find" in script for script in pages.scripts)


def test_renfe_adds_the_other_adults_in_the_search_form():
    pages = renfe()
    pages.order.travellers = [ANA, {**ANA, "name": "Luis"}]
    done, said = play(Renfe, pages)
    assert done
    assert any("pick('persona-button')" in script for script in pages.scripts)
    assert any("pick('addPersonsSidebarButton')" in script for script in pages.scripts)
    assert any('["A"].every' in script for script in pages.scripts)


def test_renfe_applies_the_golden_card_of_the_second_traveller_in_the_search_form():
    pages = renfe()
    pages.order.travellers = [ANA, {**ANA, "name": "Luis", "card_number": "123456789"}]
    pages.order.discounts = [None, "dorada"]
    done, said = play(Renfe, pages)
    assert done and "He añadido la Tarjeta Dorada de Luis." in said
    assert any("put('cardNumber', \"123456789\")" in script for script in pages.scripts)
    assert any("startsWith('footer-'))[1]" in script for script in pages.scripts)


def test_renfe_adds_children_and_babies_and_fills_their_names():
    pages = renfe()
    pages.order.kids = [{"name": "Lola", "surname": "García de la Torre", "group": "child", "birth": "10/03/2018"},
                        {"name": "Nico", "surname": "García", "group": "baby", "birth": "01/06/2025"}]
    done, said = play(Renfe, pages)
    assert done
    assert any('["P","D"].every' in script.replace(" ", "") for script in pages.scripts)
    assert any('"Lola"' in script and '"de la Torre"' in script for script in pages.scripts)
    assert any('"Nico"' in script for script in pages.scripts)


def test_renfe_picks_a_train_with_a_change_by_both_services():
    pages = renfe()
    pages.order.legs = {"out": Leg("05092+05890", date(2027, 2, 9), "09:00", "11:43", "Básico")}
    done, said = play(Renfe, pages)
    assert done and "He elegido el tren de las 09:00 y la tarifa Básico." in said
    assert any('"|05092|"' in script and '"|05890|"' in script for script in pages.scripts)
