import shutil

import pytest

from trenes.core.errors import UpstreamError, UsageError
from trenes.monitoring import notifications, scheduler, watch
from trenes.planning import planner
from trenes.storage import store

from .helpers import call, make_plan


def test_watch_target_is_saved_and_alerts_once(opened, market, monkeypatch):
    make_plan()
    sent = []
    monkeypatch.setattr(notifications, "notify", lambda *text: sent.append(text) or True)
    call("vigilar", "feb", "--una-vez", "--objetivo", "60")
    assert not sent and store.load_plan("feb")["watch"]["target_cents"] == 6000
    market.update(out=1500, back=1500)
    assert "Objetivo: 60,00" in call("vigilar", "feb", "--una-vez").output and len(sent) == 1
    assert "Sin cambios" in call("vigilar", "feb", "--una-vez").output and len(sent) == 1
    monkeypatch.setattr(shutil, "which", lambda name: "/bin/trenes")
    monkeypatch.setattr(scheduler, "schedule", lambda name, every, program: "Vale.")
    started = []
    monkeypatch.setattr(scheduler, "start", lambda name, program: started.append(
        store.load_plan(name).get("watch", {}).get("target_cents")) or len(started) < 3)
    monkeypatch.setattr(scheduler, "scheduled", lambda: [scheduler.Scheduled("feb", 6), scheduler.Scheduled("gone", 6)])
    assert "baja a 60,00" in " ".join(call("vigilar", "feb").output.split())
    listed = call("vigilar").output
    assert "feb: cada 6 horas, objetivo 60,00" in listed and "gone: cada 6 horas\n" in listed
    assert "primera consulta empieza ahora" in " ".join(call("vigilar", "feb", "--objetivo", "0").output.split())
    assert "watch" not in store.load_plan("feb")
    assert "No he podido empezar" in call("vigilar", "feb", "--objetivo", "60").output
    assert started == [6000, None, 6000]
    monkeypatch.setattr(scheduler, "unschedule", lambda name: True)
    call("vigilar", "feb", "--parar")
    assert store.load_plan("feb")["watch"]["target_cents"] == 6000
    call("vigilar", "feb", "--parar", "--objetivo", "0")
    assert "watch" not in store.load_plan("feb")


def test_watch_saving_is_saved_and_removed(opened, market, monkeypatch):
    make_plan()
    monkeypatch.setattr(notifications, "notify", lambda *text: True)
    monkeypatch.setattr(scheduler, "scheduled", lambda: [scheduler.Scheduled("feb", 6)])
    call("vigilar", "feb", "--una-vez", "--ahorro", "12,5%", "--objetivo", "10")
    assert "objetivo 10,00\u00a0€, ahorro 12,5 %" in call("vigilar").output
    market["out"] = 3000
    assert "iniciales" in call("vigilar", "feb", "--una-vez").output
    call("vigilar", "feb", "--una-vez", "--objetivo", "0")
    settings = store.load_plan("feb")["watch"]
    assert settings["saving"] == {"percent": 12.5} and "target_cents" not in settings
    call("vigilar", "feb", "--una-vez", "--ahorro", "0")
    assert "watch" not in store.load_plan("feb")
    for wrong in ("mucho", "-3", "100%", "nan"):
        with pytest.raises(UsageError, match="No entiendo el ahorro"):
            call("vigilar", "feb", f"--ahorro={wrong}")
    with pytest.raises(UsageError, match="Di qué plan"):
        call("vigilar", "--ahorro", "10")


def test_watch_minimums_are_saved_and_survive_a_broken_history(opened, market, monkeypatch, home):
    make_plan()
    monkeypatch.setattr(notifications, "notify", lambda *text: True)
    monkeypatch.setattr(scheduler, "scheduled", lambda: [scheduler.Scheduled("feb", 6)])
    call("vigilar", "feb", "--una-vez", "--minimos")
    assert "feb: cada 6 horas, mínimos" in call("vigilar").output
    (home / "history.db").write_text("broken" * 1000)
    market["out"] = 3000
    result = call("vigilar", "feb", "--una-vez")
    assert "No he comparado los mínimos" in result.output and "baja de" in result.output
    call("vigilar", "feb", "--una-vez", "--sin-minimos")
    assert "watch" not in store.load_plan("feb")


def test_watch_list_shows_the_last_checks_and_failures(opened, market, monkeypatch):
    make_plan()
    shown = [True]
    monkeypatch.setattr(notifications, "notify", lambda *text: shown[0])
    monkeypatch.setattr(scheduler, "scheduled", lambda: [scheduler.Scheduled("feb", 6)])
    assert "ninguna consulta" in call("vigilar").output
    call("vigilar", "feb", "--una-vez")
    assert "Última consulta correcta: " in call("vigilar").output and "fallado" not in call("vigilar").output
    good = watch.status("feb")["ok_at"]
    market["renfe"] = "blocked"
    call("vigilar", "feb", "--una-vez")
    assert "ha fallado: Renfe." in call("vigilar").output and watch.status("feb")["ok_at"] == good
    market.update(renfe="ok", out=4000)
    call("vigilar", "feb", "--una-vez")
    shown[0] = False
    market["out"] = 3000
    assert "Revisa con `trenes ver feb`" in call("vigilar", "feb", "--una-vez").output
    assert "No he podido mostrar el último aviso" in call("vigilar").output

    def broken(*args, **kw):
        raise UpstreamError("sin red")

    monkeypatch.setattr(planner, "refresh", broken)
    with pytest.raises(UpstreamError):
        call("vigilar", "feb", "--una-vez")
    assert "ha fallado: sin red" in call("vigilar").output


def test_history_watch_and_calendar(opened, market, monkeypatch, tmp_path):
    make_plan()
    sent = []
    monkeypatch.setattr(notifications, "notify", lambda *text: sent.append(text) or True)
    market["out"] = 4000
    assert "Viaje 1" in call("vigilar", "feb", "--una-vez").output and len(sent) == 1
    assert "Sin cambios" in call("vigilar", "feb", "--una-vez").output and len(sent) == 1
    assert "40,00" in call("historial", "feb").output
    with pytest.raises(UsageError, match="No hay viajes pagados"):
        call("calendario", "feb")
    call("marcar", "feb", "--viaje", "1", "--estado", "pagado")
    call("calendario", "feb", "--archivo", str(tmp_path / "x.ics"))
    assert (tmp_path / "x.ics").read_bytes().count(b"BEGIN:VEVENT") == 2
