import asyncio
import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from typing import TYPE_CHECKING, Any, Protocol

from trenes.browser import browser_errors
from trenes.core.errors import ApiChangedError, TrenesError, UpstreamError
from trenes.core.models import euros
from trenes.core.schedule import MONTHS
from trenes.core.stations import normalise
from trenes.operators.iryo import CARD_CODES as IRYO_CARDS
from trenes.storage import store

if TYPE_CHECKING:
    from zendriver import Browser as Driver
    from zendriver import Tab

POLL_SECONDS = 0.5
PAGE_SECONDS = 20
USER_SECONDS = 30 * 60
ANSWER_SECONDS = 15
COVERED = ("--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
           "--disable-background-timer-throttling")
TOTAL = re.compile(r"\bTotal\s+(?:Precio total\s+)?(\d[\d.]*)(?:,(\d{1,2}))?\s*€")
WAYS = {"outbound": "out", "inbound": "back"}
HELPERS = """
const byId = id => document.querySelector(`[data-testid="${id}"]`);
const byName = name => document.getElementsByName(name)[0];
const text = () => (document.querySelector('main') || document.body).innerText.replace(/\\s+/g, ' ');
const write = (name, value) => {
  const e = byName(name);
  if (!e) return false;
  e.focus();
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(e, value);
  for (const kind of ['input', 'change']) e.dispatchEvent(new Event(kind, {bubbles: true}));
  e.blur();
  return true;
};
const tick = (name, on) => { const e = byName(name); if (e && e.checked !== on) e.click(); return !!e; };
const press = e => { if (!e || e.disabled) return false; e.click(); return true; };
for (const id of ['didomi-notice-disagree-button', 'onetrust-reject-all-handler']) {
  const e = document.getElementById(id);
  if (e && e.getClientRects().length) e.click();
}
"""


class Closed(TrenesError):
    pass


class Page(Protocol):
    def ask(self, script: str) -> Any: ...


class Window:
    def __init__(self, headless: bool = False, profile: str = "chrome"):
        self._headless = headless
        self._profile = profile
        self._driver: Driver | None = None
        self._tab: Tab | None = None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()

    def _run(self, job, seconds: float):
        return asyncio.run_coroutine_threadsafe(asyncio.wait_for(job, seconds), self._loop).result()

    @property
    def tab(self) -> "Tab":
        if self._tab is None:
            raise AttributeError("No hay pestaña abierta.")
        return self._tab

    async def _open(self, url: str) -> None:
        import zendriver

        folder = store.home() / self._profile
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._driver = await zendriver.start(headless=self._headless, user_data_dir=str(folder), lang="es-ES",
                                             browser_args=list(COVERED))
        self._tab = await self._driver.get("about:blank")
        await self._tab.send(zendriver.cdp.emulation.set_focus_emulation_enabled(True))
        await self._tab.get(url)

    def open(self, url: str) -> None:
        try:
            self._run(self._open(url), 60)
        except Exception as err:
            self.close()
            raise UpstreamError(f"Chrome no ha arrancado ({type(err).__name__}).") from None

    def ask(self, script: str) -> Any:
        code = f"(async () => {{ {HELPERS}\n{script} }})().then(value => JSON.stringify(value ?? null))"
        for last in (False, True):
            try:
                answer = self._run(self.tab.evaluate(code, await_promise=True), ANSWER_SECONDS)
                return json.loads(answer) if isinstance(answer, str) else None
            except browser_errors():
                if last:
                    raise Closed("La ventana de Chrome no responde o está cerrada.") from None
                time.sleep(1)

    def close(self) -> None:
        if self._driver:
            try:
                self._run(self._driver.stop(), 10)
            except browser_errors():
                pass
            self._driver = None
        if self._thread.is_alive():
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join()
            self._loop.close()


@dataclass(frozen=True)
class Leg:
    service: str
    day: date
    leaves: str
    arrives: str
    fare: str


@dataclass
class Order:
    travellers: list[dict]
    total_cents: int
    times: list[str]
    extras: dict[str, list[dict]] = field(default_factory=dict)
    cards: bool = False
    legs: dict[str, Leg] = field(default_factory=dict)
    seat: str | None = None
    card: str | None = None
    discounts: list[str | None] = field(default_factory=list)
    kids: list[dict] = field(default_factory=list)

    def wants_seat(self, way: str) -> bool:
        return any("asiento" in e["covers"] for e in self.extras.get(way, []))


def total_of(text: str) -> int | None:
    found = TOTAL.findall(text)
    if not found:
        return None
    whole, cents = found[-1]
    return int(whole.replace(".", "")) * 100 + int(cents.ljust(2, "0") or 0)


MONTH_WORDS = "|".join(month[:3] for month in MONTHS)
DATE_SEEN = re.compile(rf"\b\d{{1,2}} (?:de )?(?:{MONTH_WORDS})|\b\d{{1,2}} \d{{1,2}} \d{{4}}\b")
TRAVELLER_COUNT = re.compile(r"\b(\d+) (?:adultos?|viajeros?(?! no\d)|pasajeros?)\b")


def date_problem(text: str, order: "Order") -> str | None:
    plain = normalise(text)
    if not DATE_SEEN.search(plain):
        return None
    for leg in order.legs.values():
        month = MONTHS[leg.day.month - 1][:3]
        patterns = (rf"\b0?{leg.day.day} (?:de )?{month}", rf"\b{month}[a-z]* 0?{leg.day.day}\b",
                    rf"\b0?{leg.day.day} 0?{leg.day.month}\b")
        if not any(re.search(pattern, plain) for pattern in patterns):
            return f"La fecha del carrito no es la de tu plan ({leg.day:%d/%m/%Y})."
    return None


def travellers_problem(text: str, order: "Order") -> str | None:
    everyone = [*order.travellers, *order.kids]
    wanted = len(everyone)
    plain = normalise(text)
    counts = {int(n) for n in TRAVELLER_COUNT.findall(plain)}
    if counts and counts != {wanted}:
        return f"El carrito tiene {'/'.join(map(str, sorted(counts)))} viajeros y tu plan {wanted}."
    names = [normalise(person["name"]) for person in everyone]
    shown = [name for name in names if name and re.search(rf"\b{re.escape(name)}\b", plain)]
    if shown and len(shown) < len(names):
        absent = [person["name"] for person, name in zip(everyone, names) if name not in shown]
        return f"En el carrito faltan estos viajeros: {', '.join(absent)}."
    return None


def cart_problem(text: str, order: "Order") -> str | None:
    return date_problem(text, order) or travellers_problem(text, order)


SELECTOR_CALL = re.compile(r"""(?:byId|byName|pick|querySelector|querySelectorAll)\(\s*(['"])(.+?)\1\s*\)""")


def missing_text(script: str, step: str) -> str:
    names = list(dict.fromkeys(match.group(2).replace('\\"', '"') for match in SELECTOR_CALL.finditer(script)))
    where = f" en el paso «{step}»" if step else ""
    if not names:
        return f"No se cumple la condición esperada{where}."
    return f"Falta {', '.join(f'«{name}»' for name in names)}{where}."


class Guide:
    last = "payment"
    step = ""
    steps: tuple[str, ...] = ()
    stages: dict[str, str] = {}
    final = "pago"

    def __init__(self, page: Page, order: Order, say: Callable[[str], None],
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 progress: Callable[[str, str], None] | None = None):
        self.page, self.order, self.say, self.sleep, self.clock = page, order, say, sleep, clock
        self.progress = progress or (lambda event, value: None)

    def path(self) -> str:
        return self.page.ask("return location.pathname;") or ""

    def wait(self, script: str, seconds: float = PAGE_SECONDS, own: str | None = None) -> Any:
        limit = self.clock() + seconds
        while not (answer := self.page.ask(script)):
            if self.clock() > limit:
                raise ApiChangedError(f"La página no es la que esperaba. {missing_text(own or script, self.step)}")
            self.sleep(POLL_SECONDS)
        return answer

    def run(self) -> bool:
        done, limit = None, self.clock() + USER_SECONDS
        while self.clock() < limit:
            path = self.path()
            if path != done:
                done = path
                self.step = path.rstrip("/").rsplit("/", 1)[-1]
                if path.rstrip("/").endswith(f"/{self.last}"):
                    self.progress("step", self.final)
                    result = self.payment()
                    self.progress("done" if result else "timeout", "")
                    return result
                if stage := self.stage(path):
                    self.progress("step", stage)
                try:
                    self.handle(path)
                except ApiChangedError as error:
                    self.progress("fail", error.message)
                    self.say(f"{error.message} Sigue tú en Chrome y yo continúo en la página siguiente.")
            self.sleep(POLL_SECONDS)
        self.progress("timeout", "")
        return False

    def stage(self, path: str) -> str | None:
        return next((self.stages[p] for p in reversed(path.split("/")) if p in self.stages), None)

    def handle(self, path: str) -> None:
        raise NotImplementedError

    def payment(self) -> bool:
        raise NotImplementedError


OUIGO_DOCUMENTS = {"dni": "DNI español", "nie": "NIE"}
OUIGO_REGIONS = {"Comunidad Valenciana": "Valencia", "Baleares": "Islas Baleares"}
OUIGO_SEATS = {"STANDARD": {"ventana": "AE", "pasillo": "BD"}, "XL": {"ventana": "AE", "pasillo": "D"}}
OUIGO_ROWS = {"STANDARD": ("ABCDE",), "XL": ("A", "DE")}
OUIGO_FAMILIES = {"esencial": "OUIGO_ESSENTIAL", "plus": "OUIGO_PLUS", "full": "OUIGO_FULL"}


def together(kind: str, free: list[str], need: int, letters: str) -> list[str] | None:
    seats = {}
    for seat in free:
        found = re.search(r"-seat-(\d+)([A-Z])$", seat)
        if found:
            seats[found.group(1), found.group(2)] = seat
    for row in sorted({row for row, _ in seats}, key=int):
        for segment in OUIGO_ROWS[kind]:
            for start in range(len(segment) - need + 1):
                run = segment[start:start + need]
                if any(letter in letters for letter in run) and all((row, letter) in seats for letter in run):
                    return [seats[row, letter] for letter in run]
    return None
OUIGO_CONTACT_FIELDS = ("customer.firstName", "customer.lastName", "customer.email", "customer.confirmEmail",
                        "customer.phoneNumber")
OUIGO_CONTACT_SUBMIT = "e2e_contact-form_submit-button"
OUIGO_GUEST = "e2e_login-invitation_guest-mode-button"
OUIGO_CONTACT_NEXT = "Siguiente"
HELPERS += f"""
const contactNext = () => byId('{OUIGO_CONTACT_SUBMIT}') || [...(document.querySelector('main') || document.body).querySelectorAll('button')].find(b => (b.innerText || '').trim().startsWith('{OUIGO_CONTACT_NEXT}'));
"""


class Ouigo(Guide):
    steps = ("viajeros", "extras", "carrito", "pago")
    stages = {"call-to-sign-in": "viajeros", "journey-package": "viajeros", "contacts": "viajeros",
              "options": "extras", "seat-map": "extras", "basket": "carrito"}

    def handle(self, path: str) -> None:
        parts = [p for p in path.split("/") if p]
        if "call-to-sign-in" in parts:
            self.guest()
        elif "journey-package" in parts:
            self.package(WAYS.get(parts[-1], "out"))
        elif "contacts" in parts:
            self.contacts()
        elif "options" in parts:
            self.options(WAYS.get(parts[-1], "out"))
        elif "seat-map" in parts:
            self.seats(next((WAYS[p] for p in parts if p in WAYS), "out"))
        elif "basket" in parts:
            self.basket()

    def leg(self, way: str) -> Leg | None:
        legs = self.order.legs
        return legs.get(way) or (next(iter(legs.values())) if len(legs) == 1 else None)

    def guest(self) -> None:
        self.wait(f"return press(byId('{OUIGO_GUEST}'));")
        self.say("He entrado en Ouigo como invitado.")

    def package(self, way: str) -> None:
        leg = self.leg(way)
        name = normalise(leg.fare) if leg else ""
        family = next((code for word, code in OUIGO_FAMILIES.items() if word in name), None)
        if not family:
            self.say("Elige la tarifa en Chrome. Después sigo yo.")
            return
        button = f"e2e_package-selection-{family}-book-now_button"
        self.wait(f"return !!byId('{button}');")
        self.wait(f"return press(byId('{button}'));")
        self.say(f"He elegido la tarifa {leg.fare if leg else ''}.")

    def contacts(self) -> None:
        self.wait(f"return !!byName('{OUIGO_CONTACT_FIELDS[0]}') && !!contactNext();",
                  own=f"return !!byName('{OUIGO_CONTACT_FIELDS[0]}') && !!byId('{OUIGO_CONTACT_SUBMIT}');")
        first = self.order.travellers[0]
        values = {"customer.firstName": first["name"], "customer.lastName": first["surname"],
                  "customer.email": first["email"], "customer.confirmEmail": first["email"],
                  "customer.phoneNumber": first["phone"]}
        for n, person in enumerate(self.order.travellers[1:], 1):
            values[f"passengers.adults.{n}.firstName"] = person["name"]
            values[f"passengers.adults.{n}.lastName"] = person["surname"]
            if person.get("phone"):
                values[f"passengers.adults.{n}.phoneNumber"] = person["phone"]
        for group, word in (("child", "children"), ("baby", "babies")):
            for n, kid in enumerate(k for k in self.order.kids if k["group"] == group):
                values[f"passengers.{word}.{n}.firstName"] = kid["name"]
                values[f"passengers.{word}.{n}.lastName"] = kid["surname"]
                values[f"passengers.{word}.{n}.birthdate"] = kid["birth"]
        self.page.ask("tick('passengers.adults.0.isCustomer', true); tick('terms.refusedCommercialInfos', true);")
        wrong = self.page.ask(f"""
            const values = {json.dumps(values)};
            for (const [name, value] of Object.entries(values)) write(name, value);
            await new Promise(done => setTimeout(done, 300));
            const plain = x => x.replace(/\\s/g, '');
            return Object.entries(values).filter(([name, value]) =>
              !byName(name) || plain(byName(name).value) !== plain(value)).map(([name]) => name);""")
        if wrong:
            self.say(f"No he podido rellenar {len(wrong)} dato{'s' * (len(wrong) != 1)}. Escríbelo en Chrome.")
        else:
            self.say("Tus datos ya están en la página y he rechazado la publicidad.")
        ready = self.discounts() if self.order.cards else True
        if wrong or not ready:
            self.say("Revisa los datos, acepta las condiciones y pulsa CONFIRMAR en Chrome. Después sigo yo.")
            return
        self.accept()

    def accept(self) -> None:
        try:
            self.wait("return tick('terms.acknowledged', true) && byName('terms.acknowledged').checked;")
            self.wait("return press(contactNext());")
            self.wait("return !location.pathname.includes('/contacts');")
        except ApiChangedError:
            self.say("Ouigo no ha aceptado los datos. Revísalos y pulsa CONFIRMAR en Chrome. Después sigo yo.")
            return
        self.say("He aceptado las condiciones de Ouigo y he confirmado los datos.")

    def discounts(self) -> bool:
        absent = [word for n, person in enumerate(self.order.travellers) for word in self.discount(n, person)]
        if absent:
            self.say(f"Completa en Chrome los datos del descuento: {', '.join(dict.fromkeys(absent))}.")
        else:
            self.say("Los datos del descuento ya están en la página.")
        return not absent

    def discount(self, n: int, person: dict) -> list[str]:
        data = {"kind": OUIGO_DOCUMENTS.get(person.get("document_type", "")), "document": person.get("document"),
                "region": normalise(OUIGO_REGIONS.get(person.get("region", ""), person.get("region", ""))),
                "card": person.get("card_number")}
        answer: list[str] | None = self.page.ask(f"""
            const data = {json.dumps(data)}, who = 'passengers.adults.{n}.', mark = 'e2e_contact-form_adult-{n + 1}_';
            const rest = ms => new Promise(done => setTimeout(done, ms));
            const plain = x => x.normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase().replace(/[^a-z]+/g, ' ').trim();
            const option = (list, text) => [...document.querySelectorAll(`[data-testid^="${{mark}}${{list}}"][role="option"]`)]
              .find(e => plain(e.textContent) === plain(text));
            const fill = (name, value) => !!value && write(name, value) && byName(name).value === value;
            const absent = [];
            const kind = byName(who + 'idDocumentType');
            if (byName(who + 'idDocument')) {{
              let ready = !!data.kind;
              if (ready && kind && plain(kind.innerText) !== plain(data.kind)) {{
                press(kind);
                await rest(600);
                press(option('id-document-type', data.kind));
                await rest(600);
                ready = plain(kind.innerText) === plain(data.kind);
              }}
              if (!ready || !fill(who + 'idDocument', data.document)) absent.push('documento de identidad');
            }}
            const region = byName(who + 'communityCode'), card = who + 'discountCards.0.serialNumber';
            if (region) {{
              const hit = data.region && option('region', data.region);
              if (hit) {{
                region.focus();
                await rest(400);
                hit.dispatchEvent(new MouseEvent('mousedown', {{bubbles: true, cancelable: true}}));
                await rest(800);
              }}
              if (!hit || plain(region.value) !== data.region) absent.push('comunidad autónoma');
            }}
            if (byName(card) && (byName(card).disabled || !fill(card, data.card))) absent.push('número del carné');
            return absent;""")
        return answer if answer is not None else ["documento de identidad", "comunidad autónoma", "número del carné"]

    def options(self, way: str) -> None:
        self.wait("return !!document.querySelector('[data-testid^=\"e2e_options_\"]');")
        for extra in self.order.extras.get(way, []):
            if "asiento" in extra["covers"] or not extra["cents"]:
                continue
            self.add(extra)
        self.confirm()

    def add(self, extra: dict) -> None:
        toggle = f"e2e_options_{extra['code']}_toggle"
        if not self.page.ask(f"return press(byId('{toggle}'));"):
            raise ApiChangedError(f"No encuentro el extra «{extra['name']}».")
        if not {"maleta", "mascota"} & set(extra["covers"]):
            return
        inputs = f"""[...document.querySelectorAll('[data-testid^="e2e_options_{extra['code']}_passenger-"]')]"""
        count = f"{inputs}.filter(e => e.tagName === 'INPUT').reduce((sum, e) => sum + Number(e.value), 0)"
        for _ in range(2 * extra["units"] + 2):
            self.sleep(POLL_SECONDS)
            now = self.page.ask(f"return {count};")
            if now == extra["units"]:
                return
            word = "increment" if now < extra["units"] else "decrement"
            if not self.page.ask(f"return press({inputs}.find(e => e.dataset.testid.endsWith('{word}') && !e.disabled));"):
                break
        raise ApiChangedError(f"No he podido poner {extra['units']} en «{extra['name']}».")

    def confirm(self) -> None:
        if not self.wait("""return press([...document.querySelectorAll('main button')].find(
            e => e.innerText.trim().toUpperCase() === 'CONFIRMAR'));"""):
            raise ApiChangedError("No encuentro el botón CONFIRMAR.")

    def seats(self, way: str) -> None:
        if not self.order.wants_seat(way):
            self.wait("return press(byId('e2e_skip-button'));")
            return
        extras = [e for e in self.order.extras[way] if "asiento" in e["covers"] or "asiento-xl" in e["covers"]]
        kind = "XL" if any("asiento-xl" in e["covers"] for e in extras) else "STANDARD"
        letters = OUIGO_SEATS[kind].get(self.order.seat or "")
        if letters and self.pick_seats(kind, letters):
            self.say(f"He elegido un asiento de {self.order.seat}.")
            self.wait("return press(byId('e2e_submit-button'));")
            return
        names = [e["name"] for e in extras]
        if letters and len(self.order.travellers) + len(self.order.kids) > 1:
            self.say(f"No encuentro asientos de {self.order.seat} juntos en un mismo coche. "
                     f"Elige los asientos en Chrome ({', '.join(names)}) y confirma. Después sigo yo.")
            return
        if letters:
            self.say(f"No encuentro un asiento de {self.order.seat} libre.")
        self.say(f"Elige el asiento en Chrome ({', '.join(names)}) y confirma. Después sigo yo.")

    def pick_seats(self, kind: str, letters: str) -> bool:
        self.wait("return !!document.querySelector('[data-testid^=\"e2e_carriage-\"]');")
        coaches = self.page.ask(f"""
            const xl = {json.dumps(kind == "XL")};
            return [...document.querySelectorAll('[data-testid^="e2e_carriage-"]')]
              .filter(e => /XL/.test(e.innerText) === xl && !/BAR/.test(e.getAttribute('aria-label') || ''))
              .map(e => e.dataset.testid);""") or []
        for coach in ["", *coaches]:
            chosen, total, free = self.seat_state(kind, coach)
            if total and chosen >= total:
                return True
            group = together(kind, free, total - chosen, letters) if total else None
            if group is None:
                continue
            for seat in group:
                self.page.ask(f"await new Promise(done => setTimeout(done, 1500)); return press(byId('{seat}'));")
            chosen, total, _ = self.seat_state(kind, "")
            return bool(total) and chosen >= total
        return False

    def seat_state(self, kind: str, coach: str) -> tuple[int, int, list[str]]:
        state = self.page.ask(f"""
            const kind = {json.dumps(kind)}, coach = {json.dumps(coach)};
            const rest = ms => new Promise(done => setTimeout(done, ms));
            if (coach) {{ press(byId(coach)); await rest(1000); }}
            const found = document.body.innerText.match(/(\\d+) de (\\d+) seleccionados/);
            const free = [...document.querySelectorAll(`[data-testid^="e2e_ES_${{kind}}-seat-"]`)]
              .filter(e => !e.disabled && e.getAttribute('aria-disabled') !== 'true' && e.getAttribute('aria-pressed') !== 'true')
              .map(e => e.dataset.testid);
            return [found ? [Number(found[1]), Number(found[2])] : [0, 0], free];""") or [[0, 0], []]
        (chosen, total), free = state
        return chosen, total, free

    def basket(self) -> None:
        self.wait("return !!byId('e2e_validate-button');")
        self.sleep(1)
        self.page.ask("""
            press(byId('e2e_suggest-flexibility-modal_skip-button'));
            tick('ttt', false);
            await new Promise(done => setTimeout(done, 500));""")
        text = self.page.ask("return text();") or ""
        total = total_of(text)
        if any(moment not in text for moment in self.order.times):
            self.say("El tren del carrito no coincide con tu plan. No sigo. Revísalo en Chrome.")
        elif problem := cart_problem(text, self.order):
            self.say(f"{problem} No sigo. Revísalo en Chrome.")
        elif total != self.order.total_cents:
            self.say(f"El carrito suma {euros(total)} y esperaba {euros(self.order.total_cents)}. "
                     "No sigo. Revísalo en Chrome y pulsa CONFIRMAR si te parece bien.")
        else:
            self.say(f"El carrito está bien: {euros(total)}.")
            self.wait("return press(byId('e2e_validate-button'));")

    def payment(self) -> bool:
        self.say("Ya estás en la página de pago. Elige cómo pagar y paga tú en Chrome.")
        return True


DEEP = """
const deep = (root = document, out = []) => {
  for (const e of root.querySelectorAll('*')) { out.push(e); if (e.shadowRoot) deep(e.shadowRoot, out); }
  return out;
};
const shown = () => deep().filter(e => e.getClientRects().length);
const pick = id => shown().find(e => e.id === id);
const button = pattern => shown().find(e => e.tagName === 'BUTTON' &&
  (pattern.test(e.getAttribute('aria-label') || '') || pattern.test((e.innerText || '').trim())));
const rest = ms => new Promise(done => setTimeout(done, ms));
const words = node => {
  let all = '';
  for (const c of (node.shadowRoot || node).childNodes) {
    if (c.nodeType === 3) all += c.textContent + ' ';
    else if (c.nodeType === 1 && !/^(STYLE|SCRIPT|NOSCRIPT)$/.test(c.tagName)) {
      if (c.tagName === 'SLOT') for (const a of c.assignedNodes()) all += a.nodeType === 3 ? a.textContent + ' ' : words(a);
      else if (c.getClientRects().length || getComputedStyle(c).display === 'contents') all += words(c);
    }
  }
  return all;
};
const put = (id, value) => {
  const e = pick(id);
  if (!e) return false;
  const kind = e.tagName === 'SELECT' ? HTMLSelectElement : HTMLInputElement;
  e.focus();
  Object.getOwnPropertyDescriptor(kind.prototype, 'value').set.call(e, value);
  for (const name of ['input', 'change']) e.dispatchEvent(new Event(name, {bubbles: true, composed: true}));
  e.blur();
  return e.value === value;
};
const putPhone = (id, value) => {
  const codes = pick('rfDropdownSearchDSId');
  const code = codes && [...codes.options].map(o => o.value).filter(v => v && value.startsWith(v))
    .sort((a, b) => b.length - a.length)[0];
  return !!code && put('rfDropdownSearchDSId', code) && put(id, value.slice(code.length));
};
"""
RENFE_FAMILY = {"familia-general": "TD_FAM_NUM_G", "familia-especial": "TD_FAM_NUM_ESP"}
RENFE_REGIONS = {"Comunidad Valenciana": "Valencia"}
ROUNDING_CENTS = 100
RENFE_DOCUMENTS = {"dni": "0021", "pasaporte": "0022", "nie": "0023"}
SEATS = {"ventana": "AD", "pasillo": "BC"}
PARTICLES = ("de", "del", "la", "las", "los", "y", "i")
RENFE_DEPARTURE = "radio-departure"
RENFE_SEARCH_BUTTON = "Buscar billetes"
RENFE_DISCOUNT_FOOTER = "footer-"


def surnames(text: str) -> tuple[str, str]:
    parts = text.split()
    if len(parts) < 2:
        return text, ""
    cut = len(parts) - 1
    while cut > 1 and parts[cut - 1].lower() in PARTICLES:
        cut -= 1
    return " ".join(parts[:cut]), " ".join(parts[cut:])


class Renfe(Guide):
    steps = ("viajeros", "tren", "extras", "pago")
    stages = {"search": "viajeros", "outbound": "tren", "inbound": "tren", "enhance-flexibility": "extras",
              "customize-travel": "extras"}
    last = "review-and-pay"

    @property
    def round_trip(self) -> bool:
        return len(self.order.legs) > 1

    def way_of(self, step: str) -> str:
        return ("back" if step == "inbound" else "out") if self.round_trip else next(iter(self.order.legs))

    @property
    def extras(self) -> list[dict]:
        return [e for way in self.order.legs for e in self.order.extras.get(way, [])]

    def wants_seat(self) -> bool:
        return any(self.order.wants_seat(way) for way in self.order.legs)

    def ask(self, script: str) -> Any:
        return self.page.ask(DEEP + script)

    def until(self, script: str) -> Any:
        return self.wait(DEEP + script, own=script)

    def handle(self, path: str) -> None:
        step = path.rstrip("/").rsplit("/", 1)[-1]
        if step == "search":
            self.search()
        elif step in ("outbound", "inbound"):
            self.train(self.way_of(step))
        elif step == "enhance-flexibility":
            self.flexibility()
        elif step == "customize-travel":
            self.customize()

    def search(self) -> None:
        if self.round_trip:
            self.until("return !!button(/^Buscar billetes/);")
        else:
            self.until(f"return !!pick('{RENFE_DEPARTURE}') && !!button(/^Buscar billetes/);")
            self.ask(f"press(pick('{RENFE_DEPARTURE}'));")
        self.sleep(1)
        if self.kinds() and not self.passengers():
            return
        if (any(self.order.discounts) or self.order.card) and not self.person_discounts():
            return
        self.until("return press(button(/^Buscar billetes/));")

    def kinds(self) -> list[str]:
        codes = {"child": "P", "baby": "D"}
        return ["A"] * (len(self.order.travellers) - 1) + [codes[kid["group"]] for kid in self.order.kids]

    def passengers(self) -> bool:
        kinds = self.kinds()
        try:
            self.until("return press(pick('persona-button'));")
            self.until("return !!pick('addDraftTraveler');")
            for n in range(1, len(kinds)):
                self.until(f"""
                    const count = () => shown().filter(e => e.tagName === 'SELECT' && e.id.startsWith('traveler-type-')).length;
                    if (count() >= {n + 1}) return true;
                    press(pick('addDraftTraveler'));
                    await rest(1000);
                    return count() >= {n + 1};""")
            self.until(f"""
                const kinds = shown().filter(e => e.tagName === 'SELECT' && e.id.startsWith('traveler-type-'));
                return kinds.length === {len(kinds)} && {json.dumps(kinds)}.every((code, i) => put(kinds[i].id, code));""")
            self.sleep(0.5)
            self.until("return press(pick('addPersonsSidebarButton'));")
            self.until(f"return shown().filter(e => e.tagName === 'BUTTON' && e.id.startsWith('footer-')).length === {len(kinds) + 1};")
        except ApiChangedError:
            self.say(f"Pon {len(self.order.travellers)} viajeros en Chrome y pulsa Buscar billetes. Después sigo yo.")
            return False
        return True

    def card_list(self) -> str:
        names = [person["name"] for person in self.order.travellers]
        return ", ".join(f"{name}: {card or 'sin descuento'}" for name, card in zip(names, self.order.discounts))

    def person_discounts(self) -> bool:
        cards = self.order.discounts or [self.order.card]
        for n, card in enumerate(cards):
            if card and not self.discount(card, n):
                return False
        return True

    def discount(self, card: str, n: int = 0) -> bool:
        person = self.order.travellers[n]
        who = f" de {person['name']}" if len(self.order.travellers) > 1 else ""
        if card == "dorada":
            return self.golden(n, who)
        if card not in RENFE_FAMILY:
            return True
        try:
            self.family(card, n)
        except ApiChangedError:
            self.say(f"Añade en Chrome el descuento de familia numerosa{who}: «Descuentos, asistencia y extras». "
                     "Guarda y pulsa Buscar billetes. Después sigo yo.")
            return False
        number = person.get("card_number")
        if not number:
            self.say(f"Escribe en Chrome el número de familia numerosa{who} y guarda. "
                     "Después pulsa Buscar billetes y sigo yo.")
            return False
        try:
            self.until(f"return put('documentNumber', {json.dumps(number)});")
            self.save_family(n)
        except ApiChangedError:
            self.say(f"No he podido guardar el descuento{who}. Revisa en Chrome el número de familia numerosa y "
                     "guarda. Después pulsa Buscar billetes y sigo yo.")
            return False
        self.say(f"He añadido el descuento de familia numerosa{who}.")
        return True

    def golden(self, n: int, who: str) -> bool:
        person = self.order.travellers[n]
        number = person.get("card_number")
        if not (number and person.get("document")):
            self.say(f"Añade la Tarjeta Dorada{who} en Chrome: «Descuentos, asistencia y extras», «Descuentos, "
                     "tarjetas y promos». Guarda y pulsa Buscar billetes. Después sigo yo.")
            return False
        try:
            self.open_person(n)
            self.until("return press(pick('tarjetasYPromociones'));")
            self.until("""
                const box = shown().find(e => e.tagName === 'INPUT' && e.id === 'TD_TDORADA');
                if (!box) return false;
                if (!box.checked) { box.click(); await rest(800); }
                return box.checked;""")
            self.until(f"""return put('documentType', {json.dumps(RENFE_DOCUMENTS[person["document_type"]])}) &&
                put('document', {json.dumps(person["document"])}) && put('cardNumber', {json.dumps(number)});""")
            self.until("return press(pick('promo-submit-button'));")
            self.until("return !pick('promo-submit-button');")
            self.until("return press(pick('saveEditButton'));")
            self.until("return !pick('saveEditButton');")
        except ApiChangedError:
            self.say(f"Renfe no ha aceptado la Tarjeta Dorada{who}. Revisa el número en Chrome, guarda y pulsa "
                     "Buscar billetes. Después sigo yo.")
            return False
        self.say(f"He añadido la Tarjeta Dorada{who}.")
        return True

    def open_person(self, n: int) -> None:
        self.until(f"return press(shown().filter(e => e.tagName === 'BUTTON' && e.id.startsWith('footer-'))[{n}]);")

    def save_family(self, n: int = 0) -> None:
        self.until("""return press(shown().find(e => e.tagName === 'BUTTON' && e.id !== 'saveEditButton' &&
            /^(Guardar|Aplicar|Añadir|Confirmar|Aceptar)/.test((e.innerText || '').trim())));""")
        self.until("return !pick('documentNumber') && press(pick('saveEditButton'));")
        self.until(f"""
            const footer = shown().filter(e => e.tagName === 'BUTTON' && e.id.startsWith('footer-'))[{n}];
            const card = footer && pick(footer.id.slice(7));
            return !pick('saveEditButton') && !!card && !/Sin descuentos/.test(card.innerText);""")

    def family(self, card: str, n: int = 0) -> None:
        person = self.order.travellers[n]
        self.open_person(n)
        self.until("return press(pick('familiaNumerosa'));")
        self.until(f"return put('dropdownLargeFamilyType', {json.dumps(RENFE_FAMILY[card])});")
        if region := person.get("region"):
            name = normalise(RENFE_REGIONS.get(region, region))
            self.until("""
                const list = pick('dropdown-search');
                if (!list) return false;
                list.dispatchEvent(new MouseEvent('mousedown', {bubbles: true, composed: true, cancelable: true}));
                return !!(await rest(1000), pick('dropmenu-listbox'));""")
            self.until(f"""
                const plain = x => x.normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase().replace(/[^a-z]+/g, ' ').trim();
                const box = pick('dropmenu-listbox');
                return !!box && press(deep(box).find(e => !e.children.length && plain(e.textContent) === {json.dumps(name)}));""")
            self.until("return !pick('dropmenu-listbox') && !!pick('birthdate');")
        if born := person.get("birth"):
            self.until(f"return put('birthdate', {json.dumps(f'{date.fromisoformat(born):%d/%m/%Y}')});")

    def train(self, way: str) -> None:
        leg = self.order.legs[way]
        marks = [*(f"|{service}|" for service in leg.service.split("+")), f"|{leg.day.isoformat()}T{leg.leaves}|"]
        self.until(f"""return press(shown().find(e => e.tagName === 'BUTTON' && e.id.startsWith('result-') &&
            {json.dumps(marks)}.every(mark => e.id.includes(mark))));""")
        self.fare(leg, way)
        self.until("return press(pick('buttonSummaryId'));")
        self.say(f"He elegido el tren de las {leg.leaves} y la tarifa {leg.fare}.")

    def fare(self, leg: Leg, way: str) -> None:
        number = self.until(f"""
            const tariffs = shown().filter(e => /^tariff-\\d+-button$/.test(e.id));
            const name = e => (e.getAttribute('aria-label') || '').replace(/^[^:]*(tarifa |: )/, '').replace(/ [\\d.,]+\\s*€$/, '');
            const hit = tariffs.find(e => name(e) === {json.dumps(leg.fare)});
            return hit && (hit.getAttribute('aria-pressed') === 'true' || press(hit)) ? hit.id.split('-')[1] : null;""")
        self.until("return !!pick('buttonSummaryId');")
        if any("silencio" in e["covers"] for e in self.order.extras.get(way, [])):
            self.ask(f"press(pick('tariff-{number}-rfCardFareSwitchInputDSId'));")

    def by_hand(self, flexible: bool) -> list[str]:
        return [e["name"] for e in self.extras if e["name"] != "incluido" and not {"asiento", "silencio"} & set(e["covers"])
                and bool({"cambios", "reembolso"} & set(e["covers"])) == flexible]

    def flexibility(self) -> None:
        if names := self.by_hand(True):
            self.say(f"Añade en Chrome: {', '.join(names)}. Después pulsa Continuar.")
            return
        self.sleep(3)
        if self.path().endswith("enhance-flexibility"):
            self.until("return location.pathname.endsWith('enhance-flexibility') ? press(pick('continuar-button')) : true;")

    def customize(self) -> None:
        self.until("return !!pick('continuar-payment');")
        wants_seat, names = self.wants_seat(), self.by_hand(False)
        if wants_seat and self.order.seat and len(self.order.travellers) == 1 and not self.round_trip:
            self.seat(SEATS[self.order.seat])
        elif wants_seat:
            names.insert(0, "los asientos" if len(self.order.travellers) > 1 or self.round_trip else "el asiento")
        if names:
            self.say(f"Añade en Chrome: {', '.join(names)}. Después pulsa Continuar.")
            return
        self.until("return press(pick('continuar-payment'));")

    def seat(self, letters: str) -> None:
        self.until("return press(pick('seat-card-button'));")
        self.until("return press(button(/^(Añadir|Editar) selección de asiento, viaje/));")
        quiet = any("silencio" in e["covers"] for e in self.extras)
        coach = self.until(f"""
            const cars = shown().filter(e => e.id.startsWith('carriageButton-') && !e.disabled);
            const silent = e => /silencio/i.test(e.getAttribute('aria-label') || '');
            const car = cars.find(e => silent(e) === {json.dumps(quiet)}) || cars[0];
            return press(car) ? car.id.split('-')[1] : null;""")
        self.sleep(1)
        place = self.until(f"""
            const free = shown().filter(e => /^seat-{coach}-\\d+[{letters}]$/.test(e.id) &&
              e.dataset.isDisabled === 'false' && e.dataset.isSelected === 'false');
            const seat = free[Math.floor(free.length / 2)];
            if (!press(seat)) return null;
            await rest(800);
            const now = pick(seat.id);
            return now && now.dataset.isSelected === 'true' ? seat.id : null;""")
        _, car, number = place.split("-")
        self.until("return press(button(/^Continuar para añadir la selección/));")
        self.until("return press(pick('button0'));")
        self.until("return !pick('button0');")
        self.say(f"He elegido el asiento {number} del coche {int(car)}.")

    def payment(self) -> bool:
        try:
            self.until("return !!pick('payment-continue-button');")
            right = self.review()
            complete = self.travellers()
            if complete:
                self.buyer()
            if right and complete:
                self.accept()
                return True
        except ApiChangedError as error:
            self.say(f"{error.message} Completa los datos que faltan en Chrome.")
        self.say("Revisa los datos, acepta las condiciones y paga tú en Chrome.")
        return True

    def accept(self) -> None:
        self.until("""
            const box = () => deep().find(e => e.tagName === 'INPUT' && e.id === 'error-terms');
            if (!box()) return false;
            if (!box().checked) { box().click(); await rest(500); }
            if (!box().checked) {
              press(deep().find(e => e.tagName === 'LABEL' && e.htmlFor === 'error-terms'));
              await rest(500);
            }
            return box().checked;""")
        self.say("He aceptado las condiciones de Renfe.")
        if not self.ask("""return !!button(/^Pagar con Tarjeta$/) &&
                /^Accede$/.test((pick('Login')?.innerText || '').trim());"""):
            self.say("Elige cómo pagar y paga tú en Chrome.")
            return
        self.say("Pulsa «Pagar con Tarjeta» en Chrome. Se abre la pasarela: escribe tu tarjeta y paga tú.")

    def review(self) -> bool:
        text = " ".join((self.ask("return words(document.body);") or "").split())
        total = total_of(text)
        moments = [f"{leg.day.day} de {MONTHS[leg.day.month - 1]} · {leg.leaves} - {leg.arrives}"
                   for leg in self.order.legs.values()]
        forms = self.ask("return shown().filter(e => e.tagName === 'BUTTON' && e.id.startsWith('complete-')).length;")
        if problem := date_problem(text, self.order):
            self.say(f"ATENCIÓN: {problem} Revísalo antes de pagar.")
        elif any(moment not in text for moment in moments):
            self.say("ATENCIÓN: el tren de la página no coincide con tu plan. Revísalo antes de pagar.")
        elif problem := travellers_problem(text, self.order):
            self.say(f"ATENCIÓN: {problem} Revísalo antes de pagar.")
        elif isinstance(forms, int) and not isinstance(forms, bool) and forms and forms != len(self.order.travellers) + len(self.order.kids):
            self.say(f"ATENCIÓN: la página pide los datos de {forms} viajeros y tu plan tiene "
                     f"{len(self.order.travellers) + len(self.order.kids)}. Revísalo antes de pagar.")
        elif total is None or abs(total - self.order.total_cents) > (ROUNDING_CENTS if self.order.card else 0):
            self.say(f"ATENCIÓN: la página suma {euros(total)} y esperaba {euros(self.order.total_cents)}. "
                     "Revísalo antes de pagar.")
        else:
            self.say(f"El tren y el total están bien: {euros(total)}.")
            return True
        return False

    def travellers(self) -> bool:
        return (all(self.traveller(n, person) for n, person in enumerate(self.order.travellers))
                and all(self.kid(kid) for kid in self.order.kids))

    def kid(self, kid: dict) -> bool:
        first, second = surnames(kid["surname"])
        values = {"name": kid["name"], "first-surname": first}
        if second:
            values["second-surname"] = second
        self.until("""return press(shown().filter(
            e => e.tagName === 'BUTTON' && e.id.startsWith('complete-'))[0]);""")
        self.until("return !!pick('first-surname');")
        wrong = self.ask(f"""return Object.entries({json.dumps(values)}).filter(([id, value]) => !put(id, value))
            .map(([id]) => id);""")
        if kid.get("document") and not wrong:
            wrong = self.ask(f"""
                const kind = put('document-type', {json.dumps(RENFE_DOCUMENTS[kid["document_type"]])});
                await rest(300);
                return kind && put('document-number', {json.dumps(kid["document"])}) ? [] : ['document-number'];""")
        if wrong is None or wrong:
            raise ApiChangedError("No he podido rellenar los datos del niño.")
        self.until("return press(pick('traveller-data-submit-button'));")
        if self.ask("await rest(1500); return !!pick('traveller-data-submit-button');"):
            parent = self.order.travellers[0]
            self.until(f"""return putPhone('phone-number', {json.dumps(parent["phone"])}) &&
                put('email', {json.dumps(parent["email"])});""")
            self.until("return press(pick('traveller-data-submit-button'));")
        self.until("return !pick('traveller-data-submit-button');")
        return True

    def traveller(self, n: int, person: dict) -> bool:
        first, second = surnames(person["surname"])
        values = {"name": person["name"], "first-surname": first, "email": person["email"]}
        if second:
            values["second-surname"] = second
        self.until("""return press(shown().filter(
            e => e.tagName === 'BUTTON' && e.id.startsWith('complete-'))[0]);""")
        self.until("return !!pick('first-surname') && !!pick('email');")
        wrong = self.ask(f"""
            const wrong = Object.entries({json.dumps(values)}).filter(([id, value]) => !put(id, value)).map(([id]) => id);
            if (!putPhone('phone-number', {json.dumps(person["phone"])})) wrong.push('phone-number');
            return wrong;""")
        if person.get("document") and not wrong:
            wrong = self.ask(f"""
                const kind = put('document-type', {json.dumps(RENFE_DOCUMENTS[person["document_type"]])});
                await rest(300);
                return kind && put('document-number', {json.dumps(person["document"])}) ? [] : ['document-number'];""")
        if wrong is None or wrong:
            raise ApiChangedError("No he podido rellenar todos los datos del viajero.")
        if not person.get("document"):
            self.say(f"Falta el documento de {person['name']}. Escríbelo en Chrome, pulsa Guardar y completa "
                     "los demás viajeros y el comprador.")
            return False
        self.until("return press(pick('traveller-data-submit-button'));")
        self.until("return !pick('traveller-data-submit-button');")
        return True

    def buyer(self) -> None:
        person = self.order.travellers[0]
        self.until("return press(shown().find(e => e.tagName === 'BUTTON' && e.id === 'buyerId'));")
        self.until("return !!pick('buyer-data-email');")
        self.sleep(1)
        if not self.ask(f"""return putPhone('buyer-data-phone-number', {json.dumps(person["phone"])}) &&
                put('buyer-data-email', {json.dumps(person["email"])});"""):
            raise ApiChangedError("No he podido rellenar los datos del comprador.")
        self.until("return press(pick('add-edit-buyer-submit-button'));")
        self.until("return !pick('add-edit-buyer-submit-button');")
        self.say("Los datos del viajero y del comprador ya están en la página.")


IRYO_REGIONS = {"Asturias": "Principado de Asturias", "Baleares": "Islas Baleares", "Canarias": "Islas Canarias",
                "Madrid": "Comunidad de Madrid", "Murcia": "Región de Murcia", "Navarra": "Comunidad Foral Navarra"}
IRYO_ADDONS = {"mascota": "Mascota", "maleta": "Maleta"}
IRYO_PRODUCTS = (("infinita bistro", "PI_GRFLEX2"), ("infinita", "PS_CFFLEX2"), ("", "PT_FLEX2"))
HUMAN_SECONDS = 180
IRYO = """
const qa = value => document.querySelector(`[data-qa="${value}"]`);
const seen = e => !!e && e.getClientRects().length > 0;
const put = (id, value) => {
  const e = document.getElementById(id);
  if (!e) return false;
  e.focus();
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(e, value);
  for (const kind of ['input', 'change']) e.dispatchEvent(new Event(kind, {bubbles: true}));
  e.blur();
  return e.value === value;
};
const next = () => [...document.querySelectorAll('button')].filter(b => seen(b) && /^(CONTINUAR|IR A PAGO)$/i.test(b.innerText.trim())).at(-1);
const rest = ms => new Promise(done => setTimeout(done, ms));
const choose = async (id, label) => {
  const button = qa(id + '-button');
  if (!button) return false;
  button.click();
  await rest(500);
  const option = [...document.querySelectorAll(`[data-qa="${id}-menu"] [role="option"]`)].find(o => o.innerText.trim() === label);
  if (!option) return false;
  option.click();
  await rest(300);
  return (document.getElementById('input-' + id)?.value || button.innerText).includes(label);
};
const addon = async (side, word) => {
  const buttons = [...document.querySelectorAll(`[data-qa^="button-add${side}bound"]`)];
  for (const holder of buttons) {
    let box = holder;
    while (box.parentElement && box.parentElement.querySelectorAll(`[data-qa^="button-add${side}bound"]`).length === 1) box = box.parentElement;
    if (!new RegExp(word, 'i').test(box.innerText)) continue;
    const button = holder.querySelector('button');
    if (!button || !/^a[ñn]adir$/i.test(button.innerText.trim())) return false;
    button.click();
    await rest(1200);
    return /quitar/i.test(box.innerText);
  }
  return false;
};
const reject = [...document.querySelectorAll('button')].find(b => seen(b) && b.innerText.trim() === 'RECHAZAR TODAS');
if (reject) reject.click();
"""


class Iryo(Guide):
    steps = ("tren", "extras", "viajeros", "asiento", "pago")
    stages = {"travels": "tren", "addons": "extras", "passengers": "viajeros"}

    def stage(self, path: str) -> str | None:
        return "asiento" if "seat" in path.rstrip("/").rsplit("/", 1)[-1] else super().stage(path)
    @property
    def leg(self) -> Leg:
        return next(iter(self.order.legs.values()))

    def ask(self, script: str) -> Any:
        return self.page.ask(IRYO + script)

    def until(self, script: str, seconds: float = PAGE_SECONDS) -> Any:
        return self.wait(IRYO + script, seconds, script)

    def handle(self, path: str) -> None:
        step = path.rstrip("/").rsplit("/", 1)[-1]
        if step == "travels":
            self.travels()
        elif step == "addons":
            self.addons()
        elif step == "passengers":
            self.passengers()
        elif "seat" in step:
            self.seats()

    def travels(self) -> None:
        if self.ask("return /just a moment|un momento/i.test(document.title);"):
            self.say("Iryo pide comprobar que eres una persona. Marca la casilla en Chrome.")
            self.until("return !/just a moment|un momento/i.test(document.title);", HUMAN_SECONDS)
        legs = list(self.order.legs.values())
        for position, leg in enumerate(legs):
            self.pick(leg, "in" if position else "out", position + 1 == len(legs))
            self.say(f"He elegido el tren de las {leg.leaves} con la tarifa {leg.fare}.")

    def pick(self, leg: Leg, way: str, last: bool) -> None:
        leaves = leg.leaves
        plain = normalise(leg.fare)
        product = next(code for words, code in IRYO_PRODUCTS if plain.startswith(words))
        cell = f"[data-qa^=\"select-travel-{way}Schedule-cell\"][data-qa*=\"_{product}-\"][data-qa$=\"-{leaves}\"]"
        self.until(f"return !!document.querySelector({json.dumps(cell)});")
        self.ask(f"document.querySelector({json.dumps(cell)}).querySelector('.ilsa-schedule__bundle--selectable, div')"
                 ".click(); return true;")
        name = leg.fare.upper()
        self.until(f"""
            if (!location.pathname.endsWith('/travels')) return true;
            const cards = [...document.querySelectorAll('[data-qa^="ilsa-travel-type-picker_"][data-qa$="-{leaves}"]')];
            if (!cards.length) return false;
            const label = c => (c.closest('article')?.textContent || '').replace(/\\s+/g, ' ').trim().toUpperCase();
            const name = {json.dumps(name)};
            const card = cards.find(c => label(c).startsWith(name) && !/^ ?[A-ZÁÉÍÓÚÑ]/.test(label(c).slice(name.length)))
              || cards[0];
            card.parentElement.querySelector('button').click();
            return true;""")
        if last:
            self.until("return !location.pathname.endsWith('/travels');")
        else:
            self.until("return !!document.querySelector('[data-qa^=\"select-travel-inSchedule-cell\"]');")

    def addons(self) -> None:
        self.until("return !!next();")
        added: list[str] = []
        by_hand: list[str] = []
        for position, key in enumerate(self.order.legs or {"out": None}):
            side = "in" if position else "out"
            for extra in self.order.extras.get(key, []):
                if not extra.get("cents") or "asiento" in extra["covers"]:
                    continue
                word = next((IRYO_ADDONS[code] for code in extra["covers"] if code in IRYO_ADDONS), None)
                if word and extra.get("units", 1) == 1 and self.ask(f"return await addon({json.dumps(side)}, {json.dumps(word)});"):
                    added.append(extra["name"])
                else:
                    by_hand.append(extra["name"])
        if added:
            self.say(f"He añadido: {', '.join(dict.fromkeys(added))}.")
        if by_hand:
            self.say(f"Añade en Chrome: {', '.join(dict.fromkeys(by_hand))}. Después pulsa CONTINUAR y sigo yo.")
            return
        self.ask("next().click(); return true;")
        if not added:
            self.say("Sin extras: he pulsado CONTINUAR.")

    def passengers(self) -> None:
        person = self.order.travellers[0]
        first, second = surnames(person["surname"])
        values = {"ilsa-purchaser-name": person["name"], "ilsa-purchaser-firstSurname": first,
                  "ilsa-purchaser-secSurname": second, "ilsa-purchaser-phoneNumber-input": person["phone"],
                  "ilsa-purchaser-email": person["email"], "ilsa-purchaser-emailConfirmation": person["email"]}
        without, without_card = [], []
        for index, traveller in enumerate(self.order.travellers):
            document = traveller.get("document") if traveller.get("document_type") == "dni" else None
            prefix = "ilsa-purchaser-" if index == 0 else f"ilsa-passenger-{index}-"
            if document:
                values[f"{prefix}documentNumber"] = document
            else:
                without.append(traveller["name"])
            if index:
                one, two = surnames(traveller["surname"])
                values.update({f"{prefix}name": traveller["name"], f"{prefix}firstSurname": one,
                               f"{prefix}secSurname": two})
        family: list[dict] = []
        for index, card in enumerate(self.order.discounts):
            if card not in IRYO_CARDS:
                continue
            traveller = self.order.travellers[index]
            code = IRYO_CARDS[card]
            number, region = traveller.get("card_number"), traveller.get("region")
            if not (number and region):
                without_card.append(traveller["name"])
                continue
            values[f"ilsa-passenger-{index}-{code}discountCardId"] = number
            if traveller.get("birth"):
                born = date.fromisoformat(traveller["birth"])
                values[f"ilsa-passenger-{index}-birthDate"] = f"{born:%d/%m/%Y}"
            family.append({"id": f"ilsa-passenger-{index}-{code}provinceCode", "label": IRYO_REGIONS.get(region, region)})
        types: list[dict] = []
        for position, kid in enumerate(self.order.kids, len(self.order.travellers)):
            prefix = f"ilsa-passenger-{position}-"
            one, two = surnames(kid["surname"])
            values.update({f"{prefix}name": kid["name"], f"{prefix}firstSurname": one, f"{prefix}secSurname": two,
                           f"{prefix}birthDate": kid["birth"]})
            if kid.get("document_type") == "dni" and kid.get("document"):
                values[f"{prefix}documentNumber"] = kid["document"]
                types.append({"id": f"{prefix}documentType", "label": "NIF Español"})
            else:
                types.append({"id": f"{prefix}documentType", "label": "Menor no documentado"})
        self.until("return !!document.getElementById('ilsa-purchaser-email') && !!next();")
        self.sleep(2)
        wrong = self.fill(values, types, family)
        if wrong:
            self.sleep(2)
            wrong = self.fill(values, types, family)
        summary = self.ask("return document.querySelector('.ilsa-travel-summary')?.innerText || '';")
        shown = replace(self.order, legs=dict(list(self.order.legs.items())[:1]), kids=[])
        if isinstance(summary, str) and (problem := cart_problem(summary, shown)):
            self.say(f"ATENCIÓN: {problem} Revísalo antes de pagar.")
        total = self.total()
        if total != self.order.total_cents - self.seats_cents():
            if self.order.kids:
                self.say(f"El total de Iryo con niños es {euros(total)}. El plan tenía una estimación.")
            else:
                self.say(f"ATENCIÓN: la página suma {euros(total)} y esperaba {euros(self.order.total_cents)}. "
                         "Revísalo antes de pagar.")
        if wrong or without or without_card:
            if without_card:
                self.say(f"Escribe en Chrome el carné de familia numerosa de: {', '.join(without_card)}.")
            if without:
                self.say(f"Escribe en Chrome el tipo y el número de documento de: {', '.join(without)}.")
            self.say("Revisa los datos y pulsa CONTINUAR en Chrome. Después sigo yo.")
            return
        count = len(self.order.travellers) + len(self.order.kids)
        self.say("He rellenado tus datos y he aceptado las condiciones de Iryo." if count == 1
                 else f"He rellenado los datos de los {count} viajeros y he aceptado las condiciones de Iryo.")
        for last in (False, True):
            self.ask("next()?.click(); return true;")
            try:
                self.until("return !location.pathname.endsWith('/passengers');", PAGE_SECONDS if last else 8)
                return
            except ApiChangedError:
                pass
        self.say("Iryo no ha aceptado los datos. Revísalos y pulsa CONTINUAR en Chrome. Después sigo yo.")

    def fill(self, values: dict[str, str], types: list[dict], family: list[dict]) -> list[str]:
        return self.ask(f"""
            const wrong = [];
            for (const {{id, label}} of {json.dumps(types)}) if (!await choose(id, label)) wrong.push(id);
            wrong.push(...Object.entries({json.dumps(values)}).filter(([id, value]) => !put(id, value)).map(([id]) => id));
            qa('ilsa-passenger-who-travels-PUR')?.click();
            await rest(800);
            const terms = document.getElementById('ilsa-purchaser-terms-and-policy');
            if (terms && !terms.checked) terms.click();
            for (const radio of document.querySelectorAll('[id^="ilsa-passenger-radio-special-requests-no-"]')) radio.click();
            await rest(300);
            for (const {{id, label}} of {json.dumps(family)}) if (!await choose(id, label)) wrong.push(id);
            for (const [id, value] of Object.entries({json.dumps(values)})) {{
              const e = document.getElementById(id);
              if (e && !e.disabled && e.value !== value && !wrong.includes(id)) wrong.push(id);
            }}
            if (!terms || !terms.checked) wrong.push('terms');
            return wrong;""") or []

    def seats_cents(self) -> int:
        return sum(e.get("cents", 0) for way in self.order.extras.values() for e in way if "asiento" in e["covers"])

    def total(self) -> int | None:
        text = self.ask("return document.querySelector('.ilsa-travel-summary__priceNumber')?.innerText || '';")
        found = isinstance(text, str) and re.search(r"(\d[\d.]*)\s*,\s*(\d{2})", text)
        return int(found[1].replace(".", "")) * 100 + int(found[2]) if found else None

    def seats(self) -> None:
        self.until("return !!next();")
        paid = [e["name"] for way in self.order.extras.values() for e in way if "asiento" in e["covers"] and e.get("cents")]
        if paid:
            letters = SEATS.get(self.order.seat or "")
            if letters and len(self.order.travellers) + len(self.order.kids) == 1 and self.pick_seats(letters):
                self.say(f"He elegido un asiento de {self.order.seat}.")
                self.ask("next().click(); return true;")
                return
            self.say(f"Elige el asiento en Chrome ({', '.join(dict.fromkeys(paid))}) y pulsa IR A PAGO. Después sigo yo.")
            return
        self.ask("next().click(); return true;")
        self.say("Sin elegir asiento: Iryo te da uno gratis. He pulsado IR A PAGO.")

    def pick_seats(self, letters: str) -> bool:
        for position in range(len(self.order.legs) or 1):
            if not self.ask(f"""
                if ({position}) {{ qa('seating-tabs-01-{position}')?.click(); await rest(1000); }}
                const seat = [...document.querySelectorAll('button[aria-label^="Asiento "]')].find(b =>
                  b.classList.contains('ilsa-seat--enabled') && !b.classList.contains('ilsa-seat--selected')
                  && {json.dumps(letters)}.includes(b.getAttribute('aria-label').slice(-1)));
                if (!seat) return false;
                seat.click();
                await rest(1200);
                return seat.classList.contains('ilsa-seat--selected');"""):
                return False
        return True

    def payment(self) -> bool:
        if self.seats_cents() and not self.order.kids and (total := self.total()) != self.order.total_cents:
            self.say(f"ATENCIÓN: la página suma {euros(total)} y esperaba {euros(self.order.total_cents)}. "
                     "Revísalo antes de pagar.")
        self.say("Ya estás en el pago de Iryo. Elige cómo pagar y paga tú en Chrome.")
        return True


GUIDES: dict[str, type[Guide]] = {"ouigo": Ouigo, "renfe": Renfe, "iryo": Iryo}
PROFILES = {"iryo": "iryo-chrome"}
