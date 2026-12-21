import pytest

from trenes.cli import common
from trenes.core import people
from trenes.core.errors import UsageError
from trenes.purchase import assistance_steps, can_guide, has_assistance
from trenes.storage import store

from .helpers import call


@pytest.fixture(autouse=True)
def ana(monkeypatch):
    monkeypatch.setattr(common, "need_terminal", lambda command: None)
    store.save_people({"ana": {"name": "Ana", "surname": "Dos", "card": None}})


def test_an_old_person_without_the_new_fields_loads_and_lists():
    assert people.assistance(store.people()["ana"]) == []
    assert "Asistencia" not in call("personas", "lista").output
    assert assistance_steps({"people": ["ana"], "adults": 1}, "renfe") == []
    assert not has_assistance({"people": ["ana"], "adults": 1})


def test_completar_saves_the_assistance_answers():
    call("personas", "completar", "ana", "--movilidad", "sí", "--acompanante", "no", "--atendo", "si",
         "--carne-joven", "no")
    saved = store.people()["ana"]
    assert (saved["mobility"], saved["companion"], saved["atendo"], saved["carne_joven"]) == ("si", "no", "si", "no")
    assert people.assistance(saved) == ["movilidad reducida", "asistencia en estación"]
    assert "Asistencia: movilidad reducida, asistencia en estación." in call("personas", "lista").output


CONTACT = ("--email", "ana@example.com", "--telefono", "600000000", "--nacimiento", "1990-01-01",
           "--tipo-documento", "dni", "--documento", "12345678Z")


def test_interactive_completar_asks_each_question_once():
    call("personas", "completar", "ana", *CONTACT)
    result = call("personas", "completar", "ana", input="si\nno\n\nsi\n")
    assert "silla de ruedas" in result.output
    saved = store.people()["ana"]
    assert (saved["mobility"], saved["companion"], "atendo" in saved, saved["carne_joven"]) == ("si", "no", False, "si")
    assert "Responde" not in call("personas", "completar", "ana").output


def test_a_wrong_answer_is_asked_again():
    call("personas", "completar", "ana", *CONTACT)
    result = call("personas", "completar", "ana", input="quizá\nno\nno\nno\nno\n")
    assert "Responde si o no." in result.output
    assert store.people()["ana"]["mobility"] == "no"


def test_yes_no_accepts_the_usual_answers():
    assert [people.yes_no(t) for t in ("sí", "SI", "s", "no", "N")] == ["si", "si", "si", "no", "no"]
    with pytest.raises(UsageError):
        people.yes_no("tal vez")


def test_renfe_atendo_steps_give_the_official_contacts():
    store.save_people({"ana": {"name": "Ana", "surname": "Dos", "atendo": "si"}})
    steps = assistance_steps({"people": ["ana"], "adults": 1}, "renfe")
    assert len(steps) == 1
    assert "https://www.renfe.com/es/gl/viaxar/informacion-util/servicio-de-asistencia/que-es" in steps[0]
    assert "91 320 320" in steps[0] and "91 774 40 40" in steps[0]


def test_atendo_outside_renfe_points_to_the_operator():
    store.save_people({"ana": {"name": "Ana", "surname": "Dos", "atendo": "si"}})
    (step,) = assistance_steps({"people": ["ana"], "adults": 1}, "ouigo")
    assert "Renfe" in step and "web" in step


def test_mobility_and_companion_steps_say_the_cli_does_not_fill_them():
    store.save_people({"ana": {"name": "Ana", "surname": "Dos", "mobility": "si", "companion": "si"}})
    steps = assistance_steps({"people": ["ana"], "adults": 1}, "iryo")
    assert len(steps) == 2 and all("La CLI no" in s for s in steps)


def test_a_child_with_assistance_counts_and_stops_guided_purchase():
    store.save_people({"ana": {"name": "Ana", "surname": "Dos"}, "leo": {"name": "Leo", "surname": "P", "mobility": "si"}})
    plan = {"people": ["ana"], "kid_people": ["leo"], "adults": 1, "children": 1, "babies": 0}
    assert has_assistance(plan)
    assert can_guide(plan, {}, {"operator": "renfe"}) is False
