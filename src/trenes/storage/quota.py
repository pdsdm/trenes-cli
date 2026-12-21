from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path
from threading import Lock

from trenes.core.errors import TrenesError
from trenes.storage import cache, store

LIMIT = 300
PERIOD = timedelta(minutes=30)

_guard = Lock()


def _path() -> Path:
    return cache.folder() / "iryo-asked.json"


def _asked() -> list[datetime]:
    try:
        moments = [datetime.fromisoformat(m) for m in store.read_json(_path(), [])]
        return [m for m in moments if timedelta(0) <= cache.now() - m < PERIOD]
    except (OSError, TrenesError, ValueError, TypeError):
        return []


def _save(moments: list[datetime]) -> None:
    with suppress(OSError):
        store.write_json(_path(), [m.isoformat() for m in moments])


def free_at() -> datetime | None:
    with _guard:
        asked = _asked()
    return sorted(asked)[-LIMIT] + PERIOD if len(asked) >= LIMIT else None


def use(force: bool = False) -> bool:
    with _guard:
        asked = _asked()
        if len(asked) >= LIMIT and not force:
            return False
        _save([*asked, cache.now()])
        return True


def block() -> None:
    with _guard:
        _save([cache.now()] * LIMIT)
