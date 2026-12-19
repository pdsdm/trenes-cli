import asyncio
import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from trenes.core.errors import ApiChangedError, TrenesError, UpstreamError
from trenes.core.models import euros
from trenes.storage import store

POLL_SECONDS = 0.5
PAGE_SECONDS = 20
USER_SECONDS = 30 * 60
ANSWER_SECONDS = 15
TOTAL = re.compile(r"\bTotal\s+(\d[\d.]*)(?:,(\d{1,2}))?\s*€")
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
"""


class Closed(TrenesError):
    pass


class Page(Protocol):
    def ask(self, script: str) -> Any: ...


class Window:
    def __init__(self, headless: bool = False):
        self._headless = headless
        self._driver = None
        self._tab = None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()

    def _run(self, job, seconds: float):
        return asyncio.run_coroutine_threadsafe(asyncio.wait_for(job, seconds), self._loop).result()

    async def _open(self, url: str) -> None:
        import zendriver

        folder = store.home() / "chrome"
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._driver = await zendriver.start(headless=self._headless, user_data_dir=str(folder), lang="es-ES")
        self._tab = await self._driver.get(url)

    def open(self, url: str) -> None:
        try:
            self._run(self._open(url), 60)
        except Exception:
            self.close()
            raise UpstreamError("Chrome no ha arrancado.") from None

    def ask(self, script: str) -> Any:
        code = f"(async () => {{ {HELPERS}\n{script} }})().then(value => JSON.stringify(value ?? null))"
        for last in (False, True):
            try:
                answer = self._run(self._tab.evaluate(code, await_promise=True), ANSWER_SECONDS)
                return json.loads(answer) if isinstance(answer, str) else None
            except Exception:
                if last:
                    raise Closed("La ventana de Chrome no responde o está cerrada.") from None
                time.sleep(1)

    def close(self) -> None:
        if self._driver:
            try:
                self._run(self._driver.stop(), 10)
            except Exception:
                pass
            self._driver = None
        if self._thread.is_alive():
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join()
            self._loop.close()


@dataclass
class Order:
    travellers: list[dict]
    total_cents: int
    times: list[str]
    extras: dict[str, list[dict]] = field(default_factory=dict)
    cards: bool = False

    def wants_seat(self, way: str) -> bool:
        return any("asiento" in e["covers"] for e in self.extras.get(way, []))


def total_of(text: str) -> int | None:
    found = TOTAL.findall(text)
    if not found:
        return None
    whole, cents = found[-1]
    return int(whole.replace(".", "")) * 100 + int(cents.ljust(2, "0") or 0)


class Ouigo:
    def __init__(self, page: Page, order: Order, say: Callable[[str], None],
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        self.page, self.order, self.say, self.sleep, self.clock = page, order, say, sleep, clock

    def path(self) -> str:
        return self.page.ask("return location.pathname;") or ""

    def wait(self, script: str, seconds: float = PAGE_SECONDS) -> Any:
        limit = self.clock() + seconds
        while not (answer := self.page.ask(script)):
            if self.clock() > limit:
                raise ApiChangedError("La página no es la que esperaba.")
            self.sleep(POLL_SECONDS)
        return answer

    def run(self) -> bool:
        done, limit = None, self.clock() + USER_SECONDS
        while self.clock() < limit:
            path = self.path()
            if path != done:
                done = path
                if path.rstrip("/").endswith("/payment"):
                    return self.payment()
                try:
                    self.handle(path)
                except ApiChangedError as error:
                    self.say(f"{error.message} Sigue tú en Chrome y yo continúo en la página siguiente.")
            self.sleep(POLL_SECONDS)
        return False

    def handle(self, path: str) -> None:
        parts = [p for p in path.split("/") if p]
        if "contacts" in parts:
            self.contacts()
        elif "options" in parts:
            self.options(WAYS.get(parts[-1], "out"))
        elif "seat-map" in parts:
            self.seats(next((WAYS[p] for p in parts if p in WAYS), "out"))
        elif "basket" in parts:
            self.basket()

    def contacts(self) -> None:
        self.wait("return !!byName('customer.firstName') && !!byId('e2e_contact-form_submit-button');")
        first = self.order.travellers[0]
        values = {"customer.firstName": first["name"], "customer.lastName": first["surname"],
                  "customer.email": first["email"], "customer.confirmEmail": first["email"],
                  "customer.phoneNumber": first["phone"]}
        for n, person in enumerate(self.order.travellers[1:], 1):
            values[f"passengers.adults.{n}.firstName"] = person["name"]
            values[f"passengers.adults.{n}.lastName"] = person["surname"]
            if person.get("phone"):
                values[f"passengers.adults.{n}.phoneNumber"] = person["phone"]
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
        if self.order.cards:
            self.say("Escribe en Chrome el número del carné de descuento.")
        self.say("Revisa los datos, acepta las condiciones y pulsa CONFIRMAR en Chrome. Después sigo yo.")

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
        if self.order.wants_seat(way):
            names = [e["name"] for e in self.order.extras[way] if "asiento" in e["covers"]]
            self.say(f"Elige el asiento en Chrome ({', '.join(names)}) y confirma. Después sigo yo.")
            return
        self.wait("return press(byId('e2e_skip-button'));")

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
        elif total != self.order.total_cents:
            self.say(f"El carrito suma {euros(total)} y esperaba {euros(self.order.total_cents)}. "
                     "No sigo. Revísalo en Chrome y pulsa CONFIRMAR si te parece bien.")
        else:
            self.say(f"El carrito está bien: {euros(total)}.")
            self.wait("return press(byId('e2e_validate-button'));")

    def payment(self) -> bool:
        self.say("Ya estás en la página de pago. Elige cómo pagar y paga tú en Chrome.")
        return True
