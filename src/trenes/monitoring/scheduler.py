import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import time
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path
from xml.parsers.expat import ExpatError

from trenes.core.errors import TrenesError, UsageError
from trenes.storage import store

from . import _process

LABEL = "es.trenes.vigilar"
MIN_HOURS, MAX_HOURS = 3, 24
FIRST_HOUR = 9
MARKER = re.compile(rf" # {re.escape(LABEL)}\.({store.NAME.pattern}) (\d+)h")
LOAD_TRIES = 5


@dataclass(frozen=True)
class Scheduled:
    plan: str
    every_hours: int

    def to_dict(self) -> dict:
        return asdict(self)


def _on_mac() -> bool:
    if sys.platform == "darwin":
        return True
    if sys.platform.startswith("linux"):
        return False
    raise UsageError("La vigilancia automática solo funciona en macOS y Linux.")


def _executable(text: str) -> str:
    path = shutil.which(text)
    if not path or not path.isprintable():
        raise UsageError(f"No encuentro el programa {text!r}. Instala trenes con `uv tool install`.")
    return os.path.abspath(path)


def _environment(executable: str) -> dict[str, str]:
    folders = [os.path.dirname(executable), str(Path.home() / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin",
               "/usr/bin", "/bin", "/usr/sbin", "/sbin", "/snap/bin"]
    env = {"PATH": ":".join(dict.fromkeys(folders))}
    if os.environ.get("TRENES_HOME") or os.environ.get("XDG_CONFIG_HOME"):
        env["TRENES_HOME"] = str(store.home().absolute())
    return env


def _log(plan_name: str) -> Path:
    folder = store.home().absolute() / "logs"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return folder / f"{plan_name}.log"


def _agents() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def _agent_path(plan_name: str) -> Path:
    return _agents() / f"{LABEL}.{plan_name}.plist"


def _agent(plan_name: str, every_hours: int, executable: str) -> dict:
    log = str(_log(plan_name))
    return {"Label": f"{LABEL}.{plan_name}", "ProgramArguments": [executable, "vigilar", plan_name, "--una-vez"],
            "StartInterval": every_hours * 3600, "EnvironmentVariables": _environment(executable),
            "StandardOutPath": log, "StandardErrorPath": log}


def _unload(plan_name: str) -> bool:
    return _process.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}.{plan_name}"]).returncode == 0


def _load(path: Path) -> None:
    for attempt in range(LOAD_TRIES):
        if attempt:
            time.sleep(0.5)
        done = _process.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(path)])
        if done.returncode == 0:
            return
    path.unlink(missing_ok=True)
    raise TrenesError(f"macOS no ha aceptado la vigilancia: {done.stderr.strip() or done.returncode}")


def _read_crontab() -> list[str]:
    done = _process.run(["crontab", "-l"])
    if done.returncode == 0:
        return done.stdout.split("\n")
    if "no crontab" in done.stderr.lower():
        return [""]
    raise TrenesError(f"No se puede leer el crontab: {done.stderr.strip() or done.returncode}")


def _write_crontab(lines: list[str]) -> None:
    done = _process.run(["crontab", "-"], "\n".join(lines))
    if done.returncode != 0:
        raise TrenesError(f"No se puede cambiar el crontab: {done.stderr.strip() or done.returncode}")


def _marked(line: str) -> Scheduled | None:
    _, found, tail = line.rpartition(f" # {LABEL}.")
    match = MARKER.fullmatch(found + tail)
    return Scheduled(match[1], int(match[2])) if match and not line.lstrip().startswith("#") else None


def _is_for(line: str, plan_name: str) -> bool:
    return (job := _marked(line)) is not None and job.plan == plan_name


def _cron_line(plan_name: str, every_hours: int, executable: str) -> str:
    env = {**_environment(executable), "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{os.getuid()}/bus"}
    log = str(_log(plan_name))
    if not all(text.isprintable() for text in (*env.values(), log)):
        raise UsageError("La carpeta de trenes tiene caracteres que el crontab no admite.")
    words = [f"{key}={shlex.quote(value)}" for key, value in env.items()]
    words += [shlex.quote(word) for word in (executable, "vigilar", plan_name, "--una-vez")]
    command = " ".join([*words, ">>", shlex.quote(log), "2>&1"]).replace("%", r"\%")
    hours = sorted((FIRST_HOUR + h) % 24 for h in range(0, 24, every_hours) if 24 - h >= MIN_HOURS)
    minute = zlib.crc32(plan_name.encode()) % 60
    return f"{minute} {','.join(map(str, hours))} * * * {command} # {LABEL}.{plan_name} {every_hours}h"


def schedule(plan_name: str, every_hours: int, executable: str) -> str:
    store.check_name(plan_name)
    if not MIN_HOURS <= every_hours <= MAX_HOURS:
        raise UsageError(f"Vigila cada {MIN_HOURS} horas como mínimo y cada {MAX_HOURS} como máximo.")
    mac = _on_mac()
    executable = _executable(executable)
    if mac:
        path = _agent_path(plan_name)
        data = plistlib.dumps(_agent(plan_name, every_hours, executable))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        _unload(plan_name)
        _load(path)
    else:
        line = _cron_line(plan_name, every_hours, executable)
        lines = [x for x in _read_crontab() if not _is_for(x, plan_name)]
        if lines and not lines[-1]:
            lines.pop()
        _write_crontab([*lines, line, ""])
    return f"El plan {plan_name!r} se comprueba cada {every_hours} horas."


def start(plan_name: str, executable: str) -> bool:
    store.check_name(plan_name)
    if _on_mac():
        return _process.run(["launchctl", "kickstart", f"gui/{os.getuid()}/{LABEL}.{plan_name}"]).returncode == 0
    executable = _executable(executable)
    try:
        with open(_log(plan_name), "ab") as log:
            subprocess.Popen([executable, "vigilar", plan_name, "--una-vez"], stdin=subprocess.DEVNULL, stdout=log,
                             stderr=log, env={**os.environ, **_environment(executable)}, start_new_session=True)
    except OSError:
        return False
    return True


def unschedule(plan_name: str) -> bool:
    store.check_name(plan_name)
    if _on_mac():
        path = _agent_path(plan_name)
        existed = path.exists()
        path.unlink(missing_ok=True)
        return _unload(plan_name) or existed
    lines = _read_crontab()
    kept = [x for x in lines if not _is_for(x, plan_name)]
    if len(kept) == len(lines):
        return False
    _write_crontab(kept)
    return True


def scheduled() -> list[Scheduled]:
    if not _on_mac():
        return sorted(filter(None, map(_marked, _read_crontab())), key=lambda job: job.plan)
    jobs = []
    for path in sorted(_agents().glob(f"{LABEL}.*.plist")):
        try:
            agent = plistlib.loads(path.read_bytes())
            jobs.append(Scheduled(agent["Label"].removeprefix(f"{LABEL}."), agent["StartInterval"] // 3600))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, plistlib.InvalidFileException, ExpatError):
            continue
    return jobs
