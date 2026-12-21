import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
PAGES = ROOT / "tests" / "fixtures" / "checkout"


@pytest.fixture(scope="module")
def canary():
    spec = importlib.util.spec_from_file_location("canary", ROOT / "scripts" / "canary.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def page(name: str) -> str:
    return (PAGES / name).read_text(encoding="utf-8")


def state(path: str, elements: list[dict], title: str = "Renfe", markers: list[str] | None = None) -> dict:
    return {"path": path, "title": title, "markers": markers or [], "elements": elements}


def test_saved_ouigo_contacts_page_has_every_id(canary):
    elements = canary.elements_of(page("ouigo/real/contacts.html"))
    assert canary.missing(elements, canary.OUIGO_CONTACT_CHECKS) == []


def test_saved_renfe_search_page_has_every_id(canary):
    elements = canary.elements_of(page("renfe/search.html"))
    assert canary.missing(elements, canary.RENFE_SEARCH_CHECKS) == []


def test_a_renamed_ouigo_field_is_reported(canary):
    html = page("ouigo/real/contacts.html").replace('name="customer.phoneNumber"', 'name="customer.phone"')
    absent = canary.missing(canary.elements_of(html), canary.OUIGO_CONTACT_CHECKS)
    assert absent == ["el campo name «customer.phoneNumber»"]


def test_saved_ouigo_contacts_page_with_siguiente_has_every_id(canary):
    elements = canary.elements_of(page("ouigo/real/contacts-siguiente.html"))
    assert canary.missing(elements, canary.OUIGO_CONTACT_CHECKS) == []


def test_saved_ouigo_sign_in_page_has_the_guest_button(canary):
    elements = canary.elements_of(page("ouigo/real/call-to-sign-in.html"))
    assert any(element["testid"] == canary.OUIGO_GUEST for element in elements)


def test_a_renamed_ouigo_submit_button_is_reported(canary):
    html = page("ouigo/contacts.html").replace("e2e_contact-form_submit-button", "e2e_contact-form_send")
    absent = canary.missing(canary.elements_of(html), canary.OUIGO_CONTACT_CHECKS)
    assert absent == ["el data-testid «e2e_contact-form_submit-button» o el botón con el texto «Siguiente»"]


def test_a_renamed_siguiente_button_is_reported(canary):
    html = page("ouigo/real/contacts-siguiente.html").replace(">Siguiente<", ">Seguir<")
    absent = canary.missing(canary.elements_of(html), canary.OUIGO_CONTACT_CHECKS)
    assert absent == ["el data-testid «e2e_contact-form_submit-button» o el botón con el texto «Siguiente»"]


def test_a_renamed_renfe_departure_radio_is_reported(canary):
    html = page("renfe/search.html").replace('id="radio-departure"', 'id="radio-ida"')
    absent = canary.missing(canary.elements_of(html), canary.RENFE_SEARCH_CHECKS)
    assert absent == ["el id «radio-departure»"]


def test_a_missing_discount_footer_is_reported(canary):
    html = page("renfe/search.html").replace('id="footer-1"', 'id="pie-1"')
    absent = canary.missing(canary.elements_of(html), canary.RENFE_SEARCH_CHECKS)
    assert absent == ["el botón con id que empieza por «footer-»"]


def test_a_search_button_with_another_text_is_reported(canary):
    html = page("renfe/search.html").replace("Buscar billetes", "Buscar viajes")
    absent = canary.missing(canary.elements_of(html), canary.RENFE_SEARCH_CHECKS)
    assert absent == ["el botón con el texto «Buscar billetes»"]


def test_a_text_outside_a_button_does_not_count_as_the_button(canary):
    html = '<div>Buscar billetes</div><button id="radio-departure"></button><button id="footer-1"></button>'
    absent = canary.missing(canary.elements_of(html), canary.RENFE_SEARCH_CHECKS)
    assert absent == ["el botón con el texto «Buscar billetes»"]


def test_saved_pages_are_not_taken_for_a_block(canary):
    import re

    for name in ("ouigo/real/contacts.html", "renfe/search.html"):
        html = page(name)
        title = re.search(r"<title>(.*?)</title>", html, re.S)
        markers = [mark for mark in canary.HTML_MARKS if mark in html.lower()]
        assert not canary.is_blocked(title.group(1) if title else "", markers)


def test_a_challenge_title_is_a_block(canary):
    assert canary.is_blocked("Just a moment...", [])


def test_a_challenge_script_in_the_page_is_a_block(canary):
    assert canary.is_blocked("Renfe", ["challenge-platform"])


def test_judge_reports_a_block_before_anything_else(canary):
    result = canary.judge("Ouigo", "/contacts", state("/cdn-cgi/challenge", [], "Just a moment...", []),
                          canary.OUIGO_CONTACT_CHECKS)
    assert result[0] == "blocked"


def test_judge_reports_a_page_that_is_not_the_expected_one(canary):
    result = canary.judge("Ouigo", "/contacts", state("/es-ES/basket", []), canary.OUIGO_CONTACT_CHECKS)
    assert result == ("fail", "Ouigo: no llega a /contacts (está en /es-ES/basket).")


def test_judge_lists_each_missing_id(canary):
    result = canary.judge("Renfe", "/search", state("/coext/search", []), canary.RENFE_SEARCH_CHECKS)
    assert result[0] == "fail"
    assert "el id «radio-departure»" in result[1]
    assert "el botón con el texto «Buscar billetes»" in result[1]


def test_judge_passes_when_every_id_is_there(canary):
    elements = canary.elements_of(page("renfe/search.html"))
    result = canary.judge("Renfe", "/search", state("/coext/search", elements), canary.RENFE_SEARCH_CHECKS)
    assert result[0] == "ok"


def run_with(canary, monkeypatch, outcomes):
    monkeypatch.setattr(canary, "PAUSE_SECONDS", 0)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.delenv("CANARY_SUMMARY_FILE", raising=False)
    monkeypatch.setattr(canary, "purchase_ouigo", lambda origin, destination, day: outcomes[0])
    monkeypatch.setattr(canary, "purchase_renfe", lambda: outcomes[1])
    return canary.main(["--compra"])


def test_compra_exits_zero_when_both_pages_pass(canary, monkeypatch):
    assert run_with(canary, monkeypatch, [("ok", "Ouigo: ok"), ("ok", "Renfe: ok")]) == 0


def test_compra_exits_two_when_a_page_is_blocked(canary, monkeypatch):
    assert run_with(canary, monkeypatch, [("blocked", "Ouigo: bloqueado"), ("ok", "Renfe: ok")]) == canary.BLOCKED_EXIT


def test_compra_exits_one_when_an_id_is_missing(canary, monkeypatch):
    assert run_with(canary, monkeypatch, [("ok", "Ouigo: ok"), ("fail", "Renfe: faltan ids")]) == 1


def test_a_failure_beats_a_block(canary, monkeypatch):
    assert run_with(canary, monkeypatch, [("blocked", "Ouigo: bloqueado"), ("fail", "Renfe: faltan ids")]) == 1


def test_compra_turns_an_exception_into_a_failure(canary, monkeypatch):
    def broken(origin, destination, day):
        raise RuntimeError("Chrome no arranca")

    monkeypatch.setattr(canary, "PAUSE_SECONDS", 0)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.delenv("CANARY_SUMMARY_FILE", raising=False)
    monkeypatch.setattr(canary, "purchase_ouigo", broken)
    monkeypatch.setattr(canary, "purchase_renfe", lambda: ("ok", "Renfe: ok"))
    assert canary.main(["--compra"]) == 1


def test_search_mode_is_the_default(canary, monkeypatch):
    called = []
    monkeypatch.setattr(canary, "search_main", lambda: called.append("search") or 0)
    monkeypatch.setattr(canary, "purchase_main", lambda: called.append("compra") or 0)
    assert canary.main([]) == 0
    assert called == ["search"]
