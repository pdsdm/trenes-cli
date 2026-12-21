import argparse
import asyncio
import json
import os
import sys
import time
from datetime import date, timedelta
from html.parser import HTMLParser
from typing import Any, Callable

from trenes.checkout import (
    DEEP,
    OUIGO_CONTACT_FIELDS,
    OUIGO_CONTACT_NEXT,
    OUIGO_CONTACT_SUBMIT,
    OUIGO_GUEST,
    RENFE_DEPARTURE,
    RENFE_DISCOUNT_FOOTER,
    RENFE_SEARCH_BUTTON,
)
from trenes.core.errors import ApiChangedError
from trenes.core.models import SearchResult
from trenes.core.stations import resolve
from trenes.operators import ouigo, renfe

DAYS_AHEAD = 30
PAUSE_SECONDS = 2.0
RETRY_SECONDS = 20.0
PAGE_SECONDS = 60.0
POLL_SECONDS = 1.0
BLOCKED_EXIT = 2
TITLE_MARKS = ("just a moment", "un momento", "access denied", "acceso denegado")
HTML_MARKS = ("challenge-platform", "cf-chl", "captcha-delivery")
OUIGO_CONTACT_CHECKS = [("name", field) for field in OUIGO_CONTACT_FIELDS] + [("submit", OUIGO_CONTACT_SUBMIT)]
RENFE_SEARCH_CHECKS = [("id", RENFE_DEPARTURE), ("button-id", RENFE_DISCOUNT_FOOTER), ("button-text", RENFE_SEARCH_BUTTON)]
LABELS = {
    "name": "el campo name",
    "id": "el id",
    "testid": "el data-testid",
    "button-id": "el botón con id que empieza por",
    "button-text": "el botón con el texto",
}
PROBE = """
const marks = MARKS.filter(mark => document.documentElement.outerHTML.toLowerCase().includes(mark));
const found = deep().filter(e => e.id || e.getAttribute('name') || e.getAttribute('data-testid') || e.tagName === 'BUTTON');
return JSON.stringify({
  path: location.pathname,
  title: document.title,
  markers: marks,
  elements: found.map(e => ({
    tag: e.tagName.toLowerCase(),
    id: e.id,
    name: e.getAttribute('name') || '',
    testid: e.getAttribute('data-testid') || '',
    text: e.tagName === 'BUTTON' ? (e.innerText || '') : ''
  }))
});
""".replace("MARKS", json.dumps(HTML_MARKS))
PRESS = """(() => {
  const button = document.querySelector('[data-testid="TESTID"]');
  if (button) button.click();
  return !!button;
})()"""


def refuse_browser():
    raise ApiChangedError("La web de Ouigo ya no responde a la API directa y el canary no abre Chrome.")


def check_renfe(origin, destination, day: date) -> SearchResult:
    client = renfe.Client()
    try:
        return renfe.search(client, origin, destination, day, 1)
    finally:
        client.close()


def check_ouigo(origin, destination, day: date) -> SearchResult:
    with ouigo.Client() as client:
        return ouigo.search(client, origin, destination, day, None, [None])[0]


def problem(result: SearchResult) -> str | None:
    if result.status != "ok":
        return f"estado {result.status!r}: {result.message or 'sin mensaje'}"
    if not result.trains:
        return "la respuesta no tiene trenes"
    if not any(train.fares and train.cheapest for train in result.trains):
        return "ningún tren tiene precio"
    return None


class Elements(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found: list[dict[str, str]] = []
        self.buttons: list[dict[str, str]] = []

    def handle_starttag(self, tag, attrs):
        values = {key: value or "" for key, value in attrs}
        if not (values.get("id") or values.get("name") or values.get("data-testid") or tag == "button"):
            return
        element = {"tag": tag, "id": values.get("id", ""), "name": values.get("name", ""),
                   "testid": values.get("data-testid", ""), "text": ""}
        self.found.append(element)
        if tag == "button":
            self.buttons.append(element)

    def handle_endtag(self, tag):
        if tag == "button" and self.buttons:
            self.buttons.pop()

    def handle_data(self, data):
        for button in self.buttons:
            button["text"] += data


def elements_of(html: str) -> list[dict[str, str]]:
    parser = Elements()
    parser.feed(html)
    return parser.found


def matches(element: dict[str, str], kind: str, value: str) -> bool:
    if kind == "name":
        return element["name"] == value
    if kind == "id":
        return element["id"] == value
    if kind == "testid":
        return element["testid"] == value
    if kind == "submit":
        return matches(element, "testid", value) or matches(element, "button-text", OUIGO_CONTACT_NEXT)
    if kind == "button-id":
        return element["tag"] == "button" and element["id"].startswith(value)
    if kind == "button-text":
        return element["tag"] == "button" and element["text"].strip().startswith(value)
    raise ValueError(kind)


def describe(kind: str, value: str) -> str:
    if kind == "submit":
        return f"el data-testid «{value}» o {LABELS['button-text']} «{OUIGO_CONTACT_NEXT}»"
    return f"{LABELS[kind]} «{value}»"


def missing(elements: list[dict[str, str]], checks: list[tuple[str, str]]) -> list[str]:
    return [describe(kind, value) for kind, value in checks
            if not any(matches(element, kind, value) for element in elements)]


def is_blocked(title: str, markers: list[str]) -> bool:
    return any(mark in title.lower() for mark in TITLE_MARKS) or bool(markers)


def judge(name: str, want: str, state: dict[str, Any], checks: list[tuple[str, str]]) -> tuple[str, str]:
    if is_blocked(state["title"], state["markers"]):
        return "blocked", f"{name}: la web bloquea la consulta (CAPTCHA o página de bloqueo)."
    if not state["path"].rstrip("/").endswith(want):
        return "fail", f"{name}: no llega a {want} (está en {state['path']})."
    absent = missing(state["elements"], checks)
    if absent:
        return "fail", f"{name}: en {want} faltan: {', '.join(absent)}."
    return "ok", f"{name}: {want} tiene todos los ids."


async def probe(url: str, want: str, checks: list[tuple[str, str]], press: str = "") -> dict[str, Any]:
    import zendriver

    driver = await zendriver.start(headless=True, lang="es-ES", sandbox=sys.platform != "linux",
                                   browser_connection_timeout=0.1, browser_connection_max_tries=200)
    try:
        tab = await driver.get(url)
        deadline = time.monotonic() + PAGE_SECONDS
        pressed = not press
        while True:
            if not pressed:
                pressed = bool(await tab.evaluate(PRESS.replace("TESTID", press)))
            state = json.loads(await tab.evaluate("(() => {" + DEEP + "\n" + PROBE + "})()"))
            done = is_blocked(state["title"], state["markers"]) or (
                state["path"].rstrip("/").endswith(want) and not missing(state["elements"], checks))
            if done or time.monotonic() > deadline:
                return state
            await asyncio.sleep(POLL_SECONDS)
    finally:
        await driver.stop()


def purchase_ouigo(origin, destination, day: date) -> tuple[str, str]:
    result = check_ouigo(origin, destination, day)
    found = problem(result)
    if found:
        return "fail", f"Ouigo: la búsqueda del {day} falla: {found}"
    train = next((t for t in result.trains if t.service_id and t.cheapest), None)
    url = ouigo.link(origin, destination, day, None, [{}], train)
    state = asyncio.run(probe(url, "/contacts", OUIGO_CONTACT_CHECKS, OUIGO_GUEST))
    return judge("Ouigo", "/contacts", state, OUIGO_CONTACT_CHECKS)


def purchase_renfe() -> tuple[str, str]:
    state = asyncio.run(probe(f"{renfe.WEB}/coext/search", "/search", RENFE_SEARCH_CHECKS))
    return judge("Renfe", "/search", state, RENFE_SEARCH_CHECKS)


def problems_of(outcomes: list[tuple[str, str]], status: str) -> list[str]:
    return [text for found, text in outcomes if found == status]


def write_summary(lines: list[str], failures: list[str], blocked: list[str] | None = None) -> None:
    blocked = blocked or []
    if failures:
        title = "## Canary: fallan " + ", ".join(line.split(":")[0] for line in failures)
    elif blocked:
        title = "## Canary: bloqueado " + ", ".join(line.split(":")[0] for line in blocked)
    else:
        title = "## Canary: todo bien"
    text = "\n".join([title, "", *(f"- {line}" for line in [*failures, *blocked, *lines])]) + "\n"
    for variable in ("GITHUB_STEP_SUMMARY", "CANARY_SUMMARY_FILE"):
        path = os.environ.get(variable)
        if path:
            with open(path, "a" if variable == "GITHUB_STEP_SUMMARY" else "w", encoding="utf-8") as handle:
                handle.write(text)


def run_steps(steps: list[tuple[str, Callable[[], tuple[str, str]]]], pause: float) -> int:
    outcomes = []
    for index, (name, step) in enumerate(steps):
        if index:
            time.sleep(pause)
        try:
            outcomes.append(step())
        except Exception as error:
            outcomes.append(("fail", f"{name}: {type(error).__name__}: {error}"))
    failures = problems_of(outcomes, "fail")
    blocked = problems_of(outcomes, "blocked")
    passed = problems_of(outcomes, "ok")
    for line in failures:
        print(f"CANARY FAILED. {line}", file=sys.stderr)
    for line in blocked:
        print(f"CANARY BLOCKED. {line}", file=sys.stderr)
    for line in passed:
        print(line)
    write_summary(passed, failures, blocked)
    if failures:
        return 1
    if blocked:
        return BLOCKED_EXIT
    return 0


def search_main() -> int:
    ouigo.browser = refuse_browser
    ahead = date.today() + timedelta(days=DAYS_AHEAD)
    origin, destination = resolve("Madrid"), resolve("Barcelona")
    failures = []
    passed = []
    for index, (name, check) in enumerate((("Renfe", check_renfe), ("Ouigo", check_ouigo))):
        day = max(ahead, renfe.FIRST_NEW_SHOP_DAY) if name == "Renfe" else ahead
        if index:
            time.sleep(PAUSE_SECONDS)
        try:
            result = check(origin, destination, day)
            if result.status == "upstream_unavailable":
                time.sleep(RETRY_SECONDS)
                result = check(origin, destination, day)
            found = problem(result)
        except Exception as error:
            found = f"{type(error).__name__}: {error}"
            result = None
        if found:
            failures.append(f"{name}: la búsqueda Madrid-Barcelona del {day} falla: {found}")
        else:
            line = f"{name}: {len(result.trains)} trenes el {day}, el más barato {min(t.cents for t in result.trains if t.cheapest) / 100:.2f} €"
            passed.append(line)
            print(line)
    for line in failures:
        print(f"CANARY FAILED. {line}", file=sys.stderr)
    write_summary(passed, failures)
    return 1 if failures else 0


def purchase_main() -> int:
    ahead = date.today() + timedelta(days=DAYS_AHEAD)
    origin, destination = resolve("Madrid"), resolve("Barcelona")
    steps = [("Ouigo", lambda: purchase_ouigo(origin, destination, ahead)), ("Renfe", purchase_renfe)]
    return run_steps(steps, PAUSE_SECONDS)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Comprueba que las webs de los operadores siguen igual.")
    parser.add_argument("--compra", action="store_true", help="revisa las páginas de compra sin reservar")
    args = parser.parse_args(argv)
    if args.compra:
        return purchase_main()
    return search_main()


if __name__ == "__main__":
    sys.exit(main())
