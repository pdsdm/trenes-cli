import os
import sys
import time
from datetime import date, timedelta

from trenes.core.errors import ApiChangedError
from trenes.core.models import SearchResult
from trenes.core.stations import resolve
from trenes.operators import ouigo, renfe

DAYS_AHEAD = 30
PAUSE_SECONDS = 2.0
RETRY_SECONDS = 20.0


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


def write_summary(lines: list[str], failures: list[str]) -> None:
    title = "## Canary: fallan " + ", ".join(line.split(":")[0] for line in failures) if failures else "## Canary: todo bien"
    text = "\n".join([title, "", *(f"- {line}" for line in [*failures, *lines])]) + "\n"
    for variable in ("GITHUB_STEP_SUMMARY", "CANARY_SUMMARY_FILE"):
        path = os.environ.get(variable)
        if path:
            with open(path, "a" if variable == "GITHUB_STEP_SUMMARY" else "w", encoding="utf-8") as handle:
                handle.write(text)


def main() -> int:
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


if __name__ == "__main__":
    sys.exit(main())
