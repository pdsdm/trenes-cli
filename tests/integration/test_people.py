import stat

import pytest

from trenes.cli import common
from trenes.core import people
from trenes.core.errors import UsageError
from trenes.storage import store

from .helpers import call


@pytest.fixture(autouse=True)
def ana(monkeypatch):
    monkeypatch.setattr(common, "need_terminal", lambda command: None)
    store.save_people({"ana": {"name": "Ana", "surname": "Dos", "card": "familia-general"}})


def test_complete_asks_only_for_missing_data():
    call("personas", "completar", "ana", "--email", "ana@example.com")
    result = call("personas", "completar", "ana",
                  input="600 000 000\n31/12/1990\ndni\n12345678A\n12345678z\ncataluna\n08/1\n\n\n\n\n")
    assert "Email" not in result.output and "El número de DNI no es válido." in result.output
    assert store.people()["ana"] == {
        "name": "Ana", "surname": "Dos", "card": "familia-general", "email": "ana@example.com",
        "phone": "+34600000000", "birth": "1990-12-31", "document_type": "dni", "document": "12345678Z",
        "region": "Cataluña", "card_number": "08/1"}
    assert "Pulsa" not in call("personas", "completar", "ana").output


def test_empty_answers_stay_missing():
    call("personas", "completar", "ana", input="\n" * 10)
    assert set(store.people()["ana"]) == {"name", "surname", "card"}
    assert "Falta: email" in call("personas", "lista").output


def test_list_hides_the_document_and_the_file_is_private(home):
    call("personas", "completar", "ana", "--tipo-documento", "nie", "--documento", "X1234567L")
    output = call("personas", "lista").output
    assert "••••••67L" in output and "X1234567L" not in output
    assert stat.S_IMODE((home / "people.json").stat().st_mode) == 0o600


def test_add_keeps_the_data_but_not_the_old_card():
    call("personas", "completar", "ana", "--email", "ana@example.com", "--comunidad", "Madrid", "--carne", "1")
    call("personas", "añadir", "ana", "--nombre", "Ana", "--apellidos", "Tres", "--descuento", "dorada")
    assert store.people()["ana"] == {"name": "Ana", "surname": "Tres", "card": "dorada", "email": "ana@example.com"}


def test_new_document_type_removes_the_old_number():
    call("personas", "completar", "ana", "--tipo-documento", "dni", "--documento", "12345678Z")
    call("personas", "completar", "ana", "--tipo-documento", "pasaporte")
    assert "document" not in store.people()["ana"]


@pytest.mark.parametrize("values", [
    {"email": "ana@example"}, {"phone": "12345"}, {"phone": "+34 600"}, {"birth": "31/02/1990"},
    {"birth": "2999-01-01"}, {"document": "12345678Z"}, {"document_type": "carnet"},
    {"document_type": "nie", "document": "X1234567A"}, {"document_type": "dni", "document": "٤2345678Z"},
    {"region": "París"}, {"card_number": " "}])
def test_wrong_data_is_refused(values):
    with pytest.raises(UsageError):
        people.fill({"card": "familia-general"}, values)


def test_card_data_needs_a_discount():
    assert "region" not in [f.key for f in people.needed({"card": None})]
    with pytest.raises(UsageError, match="descuento"):
        people.fill({"card": None}, {"card_number": "1"})


def test_unknown_person():
    with pytest.raises(UsageError, match="alias"):
        call("personas", "completar", "eva", "--email", "eva@example.com")


def test_the_card_question_names_the_family_card():
    labels = {f.key: f.label for f in people.needed({"card": "familia-general"})}
    assert labels["card_number"] == "Número del carné de familia numerosa"
    assert {f.key: f.label for f in people.needed({"card": "dorada"})}["card_number"] == "Número de carné"
