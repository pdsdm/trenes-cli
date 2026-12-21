import re
from pathlib import Path

import pytest

from trenes import browser
from trenes.planning import flexible
from trenes.storage import cache, quota

ROOT = Path(__file__).resolve().parents[2]
README = (ROOT / "README.md").read_text(encoding="utf-8")
COMMANDS = (ROOT / "docs" / "commands.md").read_text(encoding="utf-8")
SKILL = (ROOT / "skills" / "trenes" / "SKILL.md").read_text(encoding="utf-8")
DEFAULT_AT_ONCE = 8


def numbers(text: str, pattern: str) -> set[int]:
    return {int(found) for found in re.findall(pattern, text)}


def check(label: str, doc: str, found: set[int], expected: int) -> None:
    assert found, f"{label}: no number found in {doc}"
    assert found == {expected}, f"{label}: {doc} says {sorted(found)} but the code says {expected}"


def minutes(period) -> int:
    return int(period.total_seconds() // 60)


def hours(period) -> int:
    return int(period.total_seconds() // 3600)


def test_iryo_limit_and_window_in_readme():
    check("Iryo limit", "README.md", numbers(README, r"máximo (\d+) consultas"), quota.LIMIT)
    check("Iryo window", "README.md", numbers(README, r"consultas cada (\d+) minutos"), minutes(quota.PERIOD))


def test_iryo_limit_and_window_in_skill():
    check("Iryo limit", "SKILL.md", numbers(SKILL, r"Iryo allows (\d+) searches"), quota.LIMIT)
    check("Iryo window", "SKILL.md", numbers(SKILL, r"searches every (\d+) minutes"), minutes(quota.PERIOD))
    check("Iryo wait", "SKILL.md", numbers(SKILL, r"waits up to (\d+) minutes"), minutes(quota.PERIOD))


def test_max_travellers_in_readme():
    from trenes.cli import common

    expected = int(re.search(r"max=(\d+), help=\"Número de adultos", Path(common.__file__).read_text(encoding="utf-8")).group(1))
    check("Max travellers", "README.md", numbers(README, r"admite (\d+) viajeros"), expected)


def test_cache_durations_in_commands():
    check("Cache time", "docs/commands.md", numbers(COMMANDS, r"durante (\d+) minutos"), minutes(cache.VALID_FOR))
    check("Iryo cache time", "docs/commands.md", numbers(COMMANDS, r"Iryo se guardan (\d+) horas"), hours(cache.IRYO_VALID_FOR))


def test_cache_durations_in_skill():
    check("Cache time", "SKILL.md", numbers(SKILL, r"last (\d+) minutes"), minutes(cache.VALID_FOR))
    check("Iryo cache time", "SKILL.md", numbers(SKILL, r"or (\d+) hours for Iryo"), hours(cache.IRYO_VALID_FOR))
    check("Iryo price validity", "SKILL.md", numbers(SKILL, r"Iryo prices are valid for (\d+) hours"), hours(cache.IRYO_VALID_FOR))


def test_iryo_copy_validity_in_commands():
    from trenes.storage import copies

    check("Iryo copy validity", "docs/commands.md", numbers(COMMANDS, r"vale (\d+) horas"), hours(copies.VALID_FOR))
    check("Iryo stale price", "docs/commands.md", numbers(COMMANDS, r"tiene más de (\d+) horas"), hours(cache.IRYO_VALID_FOR))


def test_human_check_wait_in_commands():
    check("Human check wait", "docs/commands.md", numbers(COMMANDS, r"espera (\d+) minutos"), browser.HUMAN_SECONDS // 60)


def test_iryo_pages_at_once_in_commands():
    check("Iryo pages at once", "docs/commands.md", numbers(COMMANDS, r"en grupos de (\d+)"), DEFAULT_AT_ONCE)


def test_flexible_saving_in_commands():
    check("Flexible saving", "docs/commands.md", numbers(COMMANDS, r"ahorra más de (\d+) € por persona"), flexible.CENTS_PER_DAY // 100)


def test_default_at_once_matches_code():
    source = (ROOT / "src" / "trenes" / "cli" / "iryo.py").read_text(encoding="utf-8")
    found = numbers(source, r"help=\"Páginas abiertas al mismo tiempo\.\"\)\] = (\d+)")
    check("Default at once", "cli/iryo.py", found, DEFAULT_AT_ONCE)


@pytest.mark.parametrize("name", ["README.md", "docs/commands.md", "skills/trenes/SKILL.md"])
def test_doc_files_exist(name):
    assert (ROOT / name).is_file(), f"{name} is missing"
