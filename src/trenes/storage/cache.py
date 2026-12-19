import hashlib
import json
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from trenes import __version__
from trenes.core.errors import TrenesError
from trenes.core.models import SearchResult
from trenes.storage import store

VALID_FOR = timedelta(minutes=15)
IRYO_VALID_FOR = timedelta(hours=12)
KEPT = ("ok", "no_trains")


@dataclass
class Stats:
    queries: int = 0
    copies: int = 0
    waited: float = 0.0
    _active: int = 0
    _since: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @contextmanager
    def waiting(self):
        with self._lock:
            if not self._active:
                self._since = time.monotonic()
            self._active += 1
        try:
            yield
        finally:
            with self._lock:
                self._active -= 1
                if not self._active:
                    self.waited += time.monotonic() - self._since

    def count(self, queries: int = 0, copies: int = 0) -> None:
        with self._lock:
            self.queries += queries
            self.copies += copies


def now() -> datetime:
    return datetime.now(timezone.utc)


def folder() -> Path:
    return store.home() / "cache"


def _path(key: list) -> Path:
    text = json.dumps([__version__, *key], ensure_ascii=False)
    prefix = "iryo-" if key[0] == "iryo" else ""
    return folder() / f"{prefix}{hashlib.sha256(text.encode()).hexdigest()}.json"


def _valid_for(path: Path) -> timedelta:
    return IRYO_VALID_FOR if path.name.startswith("iryo-") else VALID_FOR


def _is_valid(path: Path, moment: datetime) -> bool:
    return timedelta(0) <= now() - moment < _valid_for(path)


def read(key: list) -> list[SearchResult] | None:
    try:
        saved = store.read_json(_path(key), None)
        if not saved or not _is_valid(_path(key), datetime.fromisoformat(saved["fetched_at"])):
            return None
        results = [SearchResult.from_dict(r) for r in saved["results"]]
        for result in results:
            result.cached = True
            result.trains = [t for t in result.trains if t.leaves > now()]
            if result.status == "ok" and not result.trains:
                result.status = "no_trains"
        return results
    except (OSError, TrenesError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _remove_old() -> None:
    for path in folder().glob("*.json"):
        with suppress(FileNotFoundError):
            if time.time() - path.stat().st_mtime > _valid_for(path).total_seconds():
                path.unlink()


def _write(key: list, results: list[SearchResult], moment: str) -> None:
    try:
        _remove_old()
        store.write_json(_path(key), {"fetched_at": moment, "results": [r.to_dict() for r in results]})
    except OSError:
        return


class Session:
    def __init__(self, fresh: bool = True, stats: Stats | None = None):
        self.fresh, self.stats = fresh, stats or Stats()
        self._answers: dict[Path, list[dict]] = {}
        self._locks: dict[Path, threading.Lock] = {}
        self._guard = threading.Lock()

    def get(self, key: list, ask: Callable[[], list[SearchResult]]) -> list[SearchResult]:
        path = _path(key)
        with self._guard:
            lock = self._locks.setdefault(path, threading.Lock())
        with lock:
            if path in self._answers:
                self.stats.count(copies=1)
            else:
                self._answers[path] = [r.to_dict() for r in self._load(key, ask)]
            return [SearchResult.from_dict(r) for r in self._answers[path]]

    def _load(self, key: list, ask: Callable[[], list[SearchResult]]) -> list[SearchResult]:
        if not self.fresh and (saved := read(key)) is not None:
            self.stats.count(copies=1)
            return saved
        with self.stats.waiting():
            results = ask()
        if any(r.status not in ("not_served", "not_checked") for r in results):
            self.stats.count(queries=1)
        moment = now().isoformat(timespec="seconds")
        for result in results:
            if result.status in KEPT:
                result.fetched_at = moment
        if all(r.status in KEPT for r in results):
            _write(key, results, moment)
        return results
