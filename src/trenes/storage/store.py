import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from trenes.core import discounts
from trenes.core.errors import UsageError
from trenes.core.plans import Plan, read_plan


class BusyError(UsageError):
    pass


NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,40}")


def home() -> Path:
    if path := os.environ.get("TRENES_HOME"):
        return Path(path)
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "trenes"


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read_json(path: Path, default: object) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except ValueError:
        raise UsageError(f"{path} no es un JSON válido.") from None


def check_name(name: str) -> str:
    if not NAME.fullmatch(name):
        raise UsageError(f"{name!r} no es un nombre válido. Usa letras sin tilde, números, - y _.")
    return name


def plan_path(name: str) -> Path:
    return home() / "plans" / f"{check_name(name)}.json"


def plan_names() -> list[str]:
    return sorted(p.stem for p in (home() / "plans").glob("*.json"))


def existing_plan(name: str) -> str | None:
    return next((p for p in plan_names() if p.casefold() == name.casefold()), None)


def load_plan(name: str) -> Plan:
    path = plan_path(existing_plan(name) or name)
    plan = read_json(path, None)
    if plan is None:
        raise UsageError(f"No hay ningún plan {name!r}. Planes: {', '.join(plan_names()) or 'ninguno'}.")
    return read_plan(plan, path)


def save_plan(plan: Plan) -> None:
    write_json(plan_path(plan["name"]), plan)


def people() -> dict[str, dict]:
    return read_json(home() / "people.json", {})


def save_people(data: dict[str, dict]) -> None:
    write_json(home() / "people.json", data)


def saved_cards(plan: Plan) -> list[str | None]:
    if not plan["people"]:
        return discounts.cards_of(plan)
    saved = people()
    missing = [p for p in plan["people"] if p not in saved]
    if missing:
        raise UsageError(f"El plan usa a {', '.join(missing)}, que ya no está en `trenes personas lista`.")
    return [saved[p].get("card") for p in plan["people"]]


def profiles() -> dict[str, dict]:
    return read_json(home() / "profiles.json", {})


def save_profiles(data: dict[str, dict]) -> None:
    write_json(home() / "profiles.json", data)


def pick_people(text: str | None) -> list[str]:
    if not text:
        return []
    ids = [p.strip() for p in text.split(",") if p.strip()]
    missing = [p for p in ids if p not in people()]
    if missing:
        raise UsageError(f"No conozco a: {', '.join(missing)}. Añade a cada persona con `trenes personas añadir`.")
    if len(set(ids)) != len(ids):
        raise UsageError("Una persona está dos veces en la lista.")
    return ids


@contextmanager
def lock():
    import fcntl

    home().mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(home() / "lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise BusyError("Otro comando de trenes está cambiando los planes. Espera a que termine.") from None
        yield
