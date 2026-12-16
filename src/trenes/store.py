import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .errors import UsageError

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


def read_json(path: Path, default: object) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except ValueError:
        raise UsageError(f"{path} is not valid JSON.") from None


def check_name(name: str) -> str:
    if not NAME.fullmatch(name):
        raise UsageError(f"{name!r} is not a valid name. Use letters, numbers, - and _.")
    return name


def plan_path(name: str) -> Path:
    return home() / "plans" / f"{check_name(name)}.json"


def plan_names() -> list[str]:
    return sorted(p.stem for p in (home() / "plans").glob("*.json"))


def load_plan(name: str) -> dict:
    plan = read_json(plan_path(name), None)
    if plan is None:
        raise UsageError(f"There is no plan {name!r}. Plans: {', '.join(plan_names()) or 'none'}.")
    return plan


def save_plan(plan: dict) -> None:
    write_json(plan_path(plan["name"]), plan)


def people() -> dict[str, dict]:
    return read_json(home() / "people.json", {})


def save_people(data: dict[str, dict]) -> None:
    write_json(home() / "people.json", data)


def pick_people(text: str | None) -> list[str]:
    if not text:
        return []
    ids = [p.strip() for p in text.split(",") if p.strip()]
    missing = [p for p in ids if p not in people()]
    if missing:
        raise UsageError(f"Unknown people: {', '.join(missing)}. Add them with `trenes people add`.")
    if len(set(ids)) != len(ids):
        raise UsageError("A person is in the list two times.")
    return ids


@contextmanager
def lock():
    import fcntl

    home().mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(home() / "lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise UsageError("Another trenes command is changing plans. Wait for it to finish.") from None
        yield
