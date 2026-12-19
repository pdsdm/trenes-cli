import os
import plistlib
import shutil
import subprocess

import pytest

from trenes.core.errors import TrenesError, UsageError
from trenes.monitoring import _process, notifications, scheduler

HOSTILE = '"; $(touch pwned) `id` \' & <b>x</b> %'


class System:
    def __init__(self):
        self.calls, self.crontab, self.broken, self.fail = [], None, False, {}

    def __call__(self, args, stdin=None):
        self.calls.append(args)
        code, out, err = self.fail.get(args[1], 0), "", ""
        if args[0] == "crontab":
            if self.broken:
                code, err = 1, "permission denied"
            elif args[1] == "-":
                self.crontab = stdin
            elif self.crontab is None:
                code, err = 1, "no crontab for ana"
            else:
                out = self.crontab
        return subprocess.CompletedProcess(args, code, out, err)


@pytest.fixture(autouse=True)
def system(monkeypatch, tmp_path):
    fake = System()
    monkeypatch.setattr(_process, "run", fake)
    monkeypatch.setattr(scheduler.time, "sleep", lambda _: None)
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    return fake


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(scheduler.sys, "platform", "darwin")


@pytest.fixture
def linux(monkeypatch):
    monkeypatch.setattr(scheduler.sys, "platform", "linux")


@pytest.fixture
def program(tmp_path):
    path = tmp_path / "my bin's 100%" / "trenes"
    path.parent.mkdir()
    path.write_text('#!/bin/sh\nprintf "%s\\n" "$TRENES_HOME" "$@"\n')
    path.chmod(0o755)
    return str(path)


def test_notify_passes_text_as_arguments(system, mac):
    assert notifications.notify("-e " + HOSTILE, HOSTILE + "\0")
    (args,) = system.calls
    assert args[-3:] == ["--", "-e " + HOSTILE, HOSTILE]
    assert not any("pwned" in a for a in args[:-2])
    system.fail["-e"] = 127
    assert notifications.notify("a", "b") is False


def test_notify_on_linux_and_elsewhere(system, linux, monkeypatch):
    assert notifications.notify("--help", "<b>1 & 2</b>")
    assert system.calls[0][-3:] == ["--", "--help", "&lt;b&gt;1 &amp; 2&lt;/b&gt;"]
    monkeypatch.setattr(scheduler.sys, "platform", "win32")
    assert notifications.notify("a", "b") is False
    with pytest.raises(UsageError):
        scheduler.scheduled()


@pytest.mark.parametrize("name", ["../x", "a b", "a\n* * * * * id", "$(id)", "-x", "a;id", "a%b", "", "a\n"])
def test_hostile_plan_names_are_refused(system, linux, program, name):
    with pytest.raises(UsageError):
        scheduler.schedule(name, 6, program)
    with pytest.raises(UsageError):
        scheduler.unschedule(name)
    assert system.calls == []


@pytest.mark.parametrize("hours", [0, -3, 2, 25])
def test_hours_limits(system, mac, program, hours):
    with pytest.raises(UsageError):
        scheduler.schedule("finde", hours, program)
    assert system.calls == []


def test_unknown_program_is_refused(system, mac, tmp_path):
    with pytest.raises(UsageError):
        scheduler.schedule("finde", 6, str(tmp_path / "none"))
    assert system.calls == []


def test_launch_agent(system, mac, program, tmp_path):
    assert "cada 6 horas" in scheduler.schedule("finde", 6, program)
    path = tmp_path / "user/Library/LaunchAgents/es.trenes.vigilar.finde.plist"
    agent = plistlib.loads(path.read_bytes())
    assert agent["Label"] == "es.trenes.vigilar.finde"
    assert agent["ProgramArguments"] == [program, "vigilar", "finde", "--una-vez"]
    assert agent["StartInterval"] == 21600
    assert agent["StandardOutPath"] == agent["StandardErrorPath"] == str(tmp_path / "logs/finde.log")
    assert (tmp_path / "logs").is_dir()
    assert agent["EnvironmentVariables"]["TRENES_HOME"] == str(tmp_path)
    assert {os.path.dirname(program), "/usr/bin"} <= set(agent["EnvironmentVariables"]["PATH"].split(":"))
    assert system.calls == [["launchctl", "bootout", f"gui/{os.getuid()}/es.trenes.vigilar.finde"],
                            ["launchctl", "bootstrap", f"gui/{os.getuid()}", str(path)]]
    if plutil := shutil.which("plutil"):
        assert subprocess.run([plutil, "-lint", path], capture_output=True).returncode == 0
    (path.parent / "es.trenes.vigilar.bad.plist").write_text("<plist><")
    (path.parent / "com.other.plist").write_text("x")
    assert scheduler.scheduled() == [scheduler.Scheduled("finde", 6)]
    system.fail["bootout"] = 3
    assert scheduler.unschedule("finde") is True
    assert not path.exists() and (path.parent / "com.other.plist").exists()
    assert scheduler.unschedule("finde") is False


def test_refused_launch_agent_leaves_no_file(system, mac, program, tmp_path):
    system.fail["bootstrap"] = 5
    with pytest.raises(TrenesError):
        scheduler.schedule("finde", 6, program)
    assert list((tmp_path / "user/Library/LaunchAgents").iterdir()) == []


def test_first_check_starts_now_on_mac(system, mac, program):
    assert scheduler.start("finde", program) is True
    assert system.calls == [["launchctl", "kickstart", f"gui/{os.getuid()}/es.trenes.vigilar.finde"]]
    system.fail["kickstart"] = 3
    assert scheduler.start("finde", program) is False


def test_first_check_starts_now_on_linux(linux, program, tmp_path, monkeypatch):
    started, popen = [], subprocess.Popen
    monkeypatch.setattr(scheduler.subprocess, "Popen", lambda *args, **options: started.append(popen(*args, **options)))
    assert scheduler.start("finde", program) is True
    assert started[0].wait(10) == 0
    assert (tmp_path / "logs/finde.log").read_text().splitlines() == [str(tmp_path), "vigilar", "finde", "--una-vez"]


OTHER = ("# mine\r\n\n  MAILTO=ana@example.com  \n0 5 * * * backup\t%d \x0c\x85 \udcff\n"
         "# 0 1 * * * x # es.trenes.vigilar.finde 6h\n1 1 * * * y # es.trenes.vigilar.finde 6h extra\n")


def test_crontab_keeps_every_other_line(system, linux, program):
    system.crontab = OTHER
    scheduler.schedule("finde", 6, program)
    scheduler.schedule("finde-2", 12, program)
    scheduler.schedule("finde", 8, program)
    assert system.crontab.startswith(OTHER)
    assert system.crontab.count("\n") == OTHER.count("\n") + 2
    assert scheduler.scheduled() == [scheduler.Scheduled("finde", 8), scheduler.Scheduled("finde-2", 12)]
    assert scheduler.unschedule("finde") is True
    assert scheduler.scheduled() == [scheduler.Scheduled("finde-2", 12)]
    assert scheduler.unschedule("finde-2") is True
    assert system.crontab == OTHER
    count = len(system.calls)
    assert scheduler.unschedule("finde") is False
    assert system.calls[count:] == [["crontab", "-l"]]


def test_crontab_without_final_newline_or_empty(system, linux, program):
    system.crontab = "0 5 * * * backup"
    scheduler.schedule("finde", 6, program)
    assert system.crontab.startswith("0 5 * * * backup\n")
    system.crontab = None
    assert scheduler.scheduled() == []
    scheduler.schedule("finde", 6, program)
    assert system.crontab.count("\n") == 1 and system.crontab.endswith("\n")


def test_unreadable_crontab_is_never_overwritten(system, linux, program):
    system.broken = True
    for action in (lambda: scheduler.schedule("finde", 6, program), lambda: scheduler.unschedule("finde")):
        with pytest.raises(TrenesError):
            action()
    assert ["crontab", "-"] not in system.calls


@pytest.mark.parametrize("every", range(3, 25))
def test_cron_hours_are_never_closer_than_the_minimum(linux, program, every):
    hours = [int(h) for h in scheduler._cron_line("finde", every, program).split()[1].split(",")]
    assert all(b - a >= 3 for a, b in zip(hours, [*hours[1:], hours[0] + 24]))


def test_cron_command_survives_the_shell(linux, program, tmp_path, monkeypatch):
    home = tmp_path / HOSTILE.replace("/", "")
    monkeypatch.setenv("TRENES_HOME", str(home))
    line = scheduler._cron_line("finde", 6, program)
    command = line.split(" ", 5)[5]
    assert "%" not in command.replace(r"\%", "")
    subprocess.run(["/bin/sh", "-c", command.replace(r"\%", "%")], cwd=tmp_path, check=True)
    assert (home / "logs/finde.log").read_text().splitlines() == [str(home), "vigilar", "finde", "--una-vez"]
    assert not (tmp_path / "pwned").exists()
