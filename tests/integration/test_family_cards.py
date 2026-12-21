import pytest

from trenes.core import family_cards, people
from trenes.core.errors import UsageError


def test_the_card_format_table_covers_every_region():
    assert set(family_cards.FORMATS) == set(people.REGIONS)


def test_unknown_formats_accept_any_card_number():
    assert family_cards.accepts("Madrid", "anything 123")
    assert family_cards.example("Madrid") is None


def test_a_known_format_refuses_a_wrong_card_number(monkeypatch):
    monkeypatch.setitem(family_cards.FORMATS, "Madrid", (r"[0-9]{2}-[0-9]{5}-[0-9]{4}", "99-99999-9999"))
    with pytest.raises(UsageError, match="99-99999-9999"):
        people.fill({"card": "familia-general", "region": "Madrid"}, {"card_number": "1234"})
    saved = people.fill({"card": "familia-general", "region": "Madrid"}, {"card_number": "12-34567-8901"})
    assert saved["card_number"] == "12-34567-8901"


def test_changing_the_region_rechecks_the_stored_number(monkeypatch):
    monkeypatch.setitem(family_cards.FORMATS, "Madrid", (r"[0-9]{4}", "1234"))
    stored = {"card": "familia-general", "card_number": "abc"}
    with pytest.raises(UsageError, match="Madrid"):
        people.fill(stored, {"region": "Madrid"})

