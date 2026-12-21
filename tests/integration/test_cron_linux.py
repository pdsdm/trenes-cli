import os
import subprocess
import sys
from pathlib import Path

import pytest

from trenes.monitoring import scheduler, watch
from trenes.storage import store

from .helpers import call, make_plan

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="cron only on Linux")

SHIM = """#!{python}
import sys
from datetime import date

from trenes.core.models import Fare, SearchResult, Train
from trenes.core.schedule import MADRID
from trenes.monitoring import _process
from trenes.planning import planner

def fake(requests, operators, progress=None, fresh=True, stats=None, live=False):
    from datetime import datetime
    found = []
    for r in requests:
        days = {{"out": r.day, "back": r.back}}
        row = {{}}
        for d in ("out", "back"):
            if not days[d]:
                row[d] = []
                continue
            at = lambda h, m: datetime(days[d].year, days[d].month, days[d].day, h, m, tzinfo=MADRID).isoformat()
            train = Train("ouigo", "1900", "ouigo", at(19, 0), at(22, 0), "A", "B", 0, True,
                          [Fare("basic", 1500, "BASIC")], f"id-{{days[d]}}")
            row[d] = [SearchResult("ouigo", days[d], "ok", [train])]
        found.append(row)
    return found

planner.search = fake
real_run = _process.run

def run(args, stdin=None):
    if args[0] == "notify-send":
        import subprocess
        return subprocess.CompletedProcess(args, 127, "", "notify-send: not found")
    return real_run(args, stdin)

_process.run = run
import trenes.core.schedule as schedule
schedule.today = lambda: date(2027, 1, 20)
from trenes.cli import main
sys.argv[0] = "trenes"
main()
"""

CRONTAB = """#!/bin/sh
if [ "$1" = "-l" ]; then
  if [ -f "$CRONTAB_FILE" ]; then cat "$CRONTAB_FILE"; else echo "no crontab for user" >&2; exit 1; fi
else
  cat > "$CRONTAB_FILE"
fi
"""


def write_program(path: Path, text: str) -> str:
    path.write_text(text)
    path.chmod(0o755)
    return str(path)


def test_cron_runs_with_no_terminal_and_records_a_failed_notification(market, opened, monkeypatch, tmp_path):
    bin_folder = tmp_path / "bin"
    bin_folder.mkdir()
    write_program(bin_folder / "crontab", CRONTAB)
    monkeypatch.setenv("CRONTAB_FILE", str(tmp_path / "crontab.txt"))
    monkeypatch.setenv("PATH", f"{bin_folder}:{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    make_plan()
    call("vigilar", "feb", "--una-vez", "--objetivo", "60")
    program = write_program(tmp_path / "trenes", SHIM.format(python=sys.executable))
    scheduler.schedule("feb", 6, program)
    (line,) = [x for x in (tmp_path / "crontab.txt").read_text().splitlines() if "es.trenes.vigilar.feb" in x]
    command = line.split(" ", 5)[5].rsplit(" # ", 1)[0].replace(r"\%", "%")
    done = subprocess.run(["env", "-i", "/bin/sh", "-c", command], stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=120, start_new_session=True)
    assert done.returncode == 0, done.stderr
    log = (store.home() / "logs" / "feb.log").read_text()
    assert "No he podido mostrar la notificación" in log
    assert "Traceback" not in log
    assert watch.status("feb")["notified"] is False
