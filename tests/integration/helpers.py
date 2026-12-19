from pathlib import Path

from typer.testing import CliRunner

from trenes import cli
from trenes.storage import store


def call(*args, **kwargs):
    return CliRunner().invoke(cli.app, list(args), catch_exceptions=False, **kwargs)


def flat(result):
    return " ".join(result.output.split())


def make_plan(*args, name="feb", month="febrero", back="dom"):
    result = call("plan", "Madrid", "Barcelona", "--ida", "vie", "--vuelta", back, "--mes", month, "--nombre", name, *args)
    assert result.exit_code == 0, result.output


def trip(name="feb", n=1):
    return store.load_plan(name)["trips"][n - 1]


PAGE = (Path(__file__).parents[1] / "fixtures" / "iryo.txt").read_text(encoding="utf-8")


def page(day, back=False):
    text = PAGE.replace("05 feb", f"{day:02} feb").replace("05 Febrero", f"{day:02} Febrero")
    if back:
        text = text.replace("Madrid-Atocha", "@").replace("Barcelona-Sants", "Madrid-Atocha").replace("@", "Barcelona-Sants")
    return text
