from typing import Annotated, Optional

import typer

from trenes.core import discounts, people, schedule
from trenes.core.errors import UsageError
from trenes.core.models import euros
from trenes.core.plans import Plan
from trenes.core.schedule import WEEKDAYS, Rule, month_range
from trenes.core.stations import resolve, title_name
from trenes.planning import planner
from trenes.storage import profiles, store

from . import common
from .common import Complete, Fresh, Json, PlanName, emit, out
from .display import show_plan, who_text
from .plans import complete_plan, create_plan


def people_add(person: Annotated[str, typer.Argument(metavar="ALIAS", help="Nombre corto, por ejemplo ana.")],
               name: Annotated[str, typer.Option("--nombre", "--name", prompt="Nombre")],
               surname: Annotated[str, typer.Option("--apellidos", "--surname", prompt="Apellidos")],
               birth: Annotated[Optional[str], typer.Option(
                   "--nacimiento", "--birth", help="31/12/2020. Con ella se sabe si es adulto, niño o bebé el día del viaje.")] = None,
               card: Annotated[str, typer.Option("--descuento", "--discount",
                                                 prompt=f"Descuento ({', '.join(discounts.CARDS)} o ninguno)",
                                                 help="familia-general, familia-especial, dorada, estudiante o ninguno")]
               = "ninguno") -> None:
    """Añade o cambia un viajero."""
    if not name.strip() or not surname.strip():
        raise UsageError("Hacen falta el nombre y los apellidos.")
    data = store.people()
    saved = people.renamed(data.get(person, {}), name.strip(), surname.strip(), discounts.parse(card))
    if birth is not None:
        saved["birth"] = people.birth(birth)
    data[store.check_name(person)] = saved
    store.save_people(data)
    print(f"{person} guardado.")


def people_list() -> None:
    """Lista los viajeros."""
    if not store.people():
        print("No hay personas. Añade una con `trenes personas añadir`.")
    for person, data in store.people().items():
        card = discounts.CARDS.get(data.get("card") or "")
        age = {"child": ", niño", "baby": ", bebé"}.get(people.group(data, schedule.today()), "")
        print(f"{person}: {data['name']} {data['surname']}{age}" + (f", {card.label}" if card else ""))
        if data.get("document"):
            print(f"  {people.DOCUMENTS[data['document_type']]} {people.masked(data['document'])}")
        if helped := people.assistance(data):
            print(f"  Asistencia: {', '.join(helped)}.")
        if data.get("carne_joven") == "si":
            print("  Carné joven: sí.")
        if absent := people.missing(data):
            print(f"  Falta: {', '.join(f.label.split(' (')[0].lower() for f in absent)}.")


def people_complete(person: Annotated[str, typer.Argument(metavar="ALIAS")],
                    email: Annotated[Optional[str], typer.Option("--email")] = None,
                    phone: Annotated[Optional[str], typer.Option("--telefono", "--phone", help="Con prefijo.")] = None,
                    birth: Annotated[Optional[str], typer.Option("--nacimiento", "--birth", help="31/12/1990")] = None,
                    document_type: Annotated[Optional[str], typer.Option("--tipo-documento", "--document-type",
                                                                         help="dni, nie o pasaporte")] = None,
                    document: Annotated[Optional[str], typer.Option(
                        "--documento", "--document", help="Sin esta opción, te lo pregunta y no queda en el historial "
                        "de la terminal.")] = None,
                    region: Annotated[Optional[str], typer.Option("--comunidad", "--region",
                                                                  help="Comunidad del carné de familia numerosa.")] = None,
                    card_number: Annotated[Optional[str], typer.Option("--carne", "--card-number",
                                                                       help="Número del carné de descuento.")] = None,
                    mobility: Annotated[Optional[str], typer.Option("--movilidad", "--mobility",
                                                                    help="si o no.")] = None,
                    companion: Annotated[Optional[str], typer.Option("--acompanante", "--companion",
                                                                     help="si o no.")] = None,
                    atendo: Annotated[Optional[str], typer.Option("--atendo", help="si o no.")] = None,
                    carne_joven: Annotated[Optional[str], typer.Option("--carne-joven", "--youth-card",
                                                                       help="si o no.")] = None) -> None:
    """Guarda los datos que piden las webs. Sin opciones, pregunta los que faltan."""
    options = {"email": email, "phone": phone, "birth": birth, "document_type": document_type, "document": document,
               "region": region, "card_number": card_number, "mobility": mobility, "companion": companion,
               "atendo": atendo, "carne_joven": carne_joven}
    given = {key: value for key, value in options.items() if value is not None}
    data = store.people()
    if person not in data:
        raise UsageError(f"No hay nadie con el alias {person!r}.")
    changed = people.fill(data[person], given)
    if not given:
        common.need_terminal("personas completar")
        changed = ask_missing(changed)
        changed = ask_questions(changed)
    data = store.people()
    data[person] = changed
    store.save_people(data)
    print(f"{person} guardado.")


def ask_questions(person: dict) -> dict:
    for key, text in people.QUESTIONS:
        if key in person:
            continue
        while answer := typer.prompt(f"{text} si/no, Intro para dejarlo", default="", show_default=False).strip():
            try:
                person = people.fill(person, {key: answer})
                break
            except UsageError as error:
                print(error.message)
    return person


def ask_missing(person: dict, keys: tuple[str, ...] | None = None) -> dict:
    fields = [f for f in people.missing(person) if keys is None or f.key in keys]
    if fields:
        print("Pulsa Intro para dejar un dato vacío.")
    for field in fields:
        if field.key == "document" and not person.get("document_type"):
            continue
        while answer := typer.prompt(field.label, default="", show_default=False).strip():
            try:
                person = people.fill(person, {field.key: answer})
                break
            except UsageError as error:
                print(error.message)
    return person


def people_remove(person: Annotated[str, typer.Argument(metavar="ALIAS")]) -> None:
    """Quita un viajero."""
    data = store.people()
    if data.pop(person, None) is None:
        raise UsageError(f"No hay nadie con el alias {person!r}.")
    store.save_people(data)
    print(f"{person} quitado.")


def profile_save(profile: Annotated[str, typer.Argument(metavar="PERFIL", help="Nombre corto, por ejemplo casa.")],
                 name: PlanName,
                 budget: Annotated[Optional[float], typer.Option(
                     "--presupuesto", "--budget", min=0, help="Euros al mes, para todos los viajeros.")] = None,
                 target: Annotated[Optional[float], typer.Option(
                     "--objetivo", "--target", min=0, help="Precio de un viaje para `trenes vigilar`, en euros.")] = None) -> None:
    """Guarda las opciones de un plan para repetirlas."""
    with store.lock():
        doc, saved = store.load_plan(name), store.profiles()
        title = next((n for n in saved if n.casefold() == profile.casefold()), store.check_name(profile))
        saved[title] = profiles.from_plan(doc, *(None if x is None else round(x * 100) for x in (budget, target)))
        doc["profile"] = title
        store.save_profiles(saved)
        planner.save(doc)
    print(f"Perfil {title} guardado con las opciones de {doc['name']}. Crea el mes siguiente con `trenes perfiles usar {title}`.")


def profile_text(profile: dict) -> str:
    a, b = resolve(profile["origin"]), resolve(profile["destination"])
    days = "ida {} {}".format(*rule_text(profile["out"]))
    days += ", vuelta {} {}".format(*rule_text(profile["back"])) if profile["back"] else ""
    who = ", ".join([*profile["people"], *profile.get("kid_people", [])]) or who_text(
        profile["cards"], profile.get("children", 0), profile.get("babies", 0))
    parts = [f"{title_name(a.name)} → {title_name(b.name)}", days, who]
    parts += [f"{word} {euros(profile[key])}" for word, key in (("presupuesto", "budget_cents"), ("objetivo", "target_cents"))
              if profile[key]]
    return ", ".join(parts)


def rule_text(text: str) -> tuple[str, str]:
    rule = Rule.parse(text)
    return WEEKDAYS[rule.weekday], str(rule.window)


def profile_list(as_json: Json = False) -> None:
    """Lista los perfiles."""
    if as_json:
        return emit(store.profiles())
    saved = store.profiles()
    if not saved:
        print("No hay perfiles. Guarda uno con `trenes perfiles guardar PERFIL PLAN`.")
    for title, profile in saved.items():
        print(f"{title}: {profile_text(profile)}")


def profile_remove(profile: Annotated[str, typer.Argument(metavar="PERFIL")]) -> None:
    """Quita un perfil. Sus planes se conservan."""
    with store.lock():
        title, _ = profiles.load(profile)
        store.save_profiles({k: v for k, v in store.profiles().items() if k != title})
    print(f"Perfil {title} quitado. Sus planes se conservan.")


def profile_use(profile: Annotated[str, typer.Argument(metavar="PERFIL")],
                month: Annotated[Optional[str], typer.Option(
                    "--mes", "--month", help="febrero o 2027-02. Por defecto, el mes siguiente al último plan.")] = None,
                name: Annotated[Optional[str], typer.Option("--nombre", "--name", help="Nombre del plan.")] = None,
                complete: Complete = False, fresh: Fresh = False, as_json: Json = False) -> None:
    """Crea el plan de otro mes con las opciones de un perfil."""
    doc, saved = plan_from_profile(profile, month, name, complete, fresh)
    if as_json:
        return emit(doc)
    show_plan(doc)
    if saved["budget_cents"]:
        print_budget(doc, saved["budget_cents"])
    if saved["target_cents"]:
        out.print(f"Para recibir avisos: `trenes vigilar {doc['name']} --objetivo {saved['target_cents'] / 100:g}`.")


def plan_from_profile(profile: str, month: str | None, name: str | None, complete: bool = False,
                      fresh: bool = False) -> tuple[Plan, dict]:
    title, saved = profiles.load(profile)
    made = profiles.plans_of(title, saved)
    month = month or profiles.next_month(made)
    kid_people = saved.get("kid_people", [])
    people = ",".join([*saved["people"], *kid_people]) or None
    kids = {} if people else {"children": saved.get("children") or None, "babies": saved.get("babies") or None}
    cards = None if people else ",".join(card or "ninguno" for card in saved["cards"])
    limit = saved["max_price_cents"]
    extra = {k: saved[k] for k in ("flexible", "budget_cents") if saved.get(k)}
    doc = create_plan(saved["origin"], saved["destination"], saved["out"], saved["back"], month, None, None, people,
                      None if people else len(saved["cards"]), cards, limit / 100 if limit else None, saved["prefer"],
                      saved.get("arrive_by"), saved.get("direct", False), ",".join(saved["operators"]),
                      name or f"{title}-{month_range(month)[0]:%Y-%m}", False, fresh, False,
                      planned=lambda day: profiles.planned(made, day), profile=title, **kids, **extra)
    if complete:
        doc = complete_plan(doc["name"])
    return doc, saved


def print_budget(doc: Plan, budget: int) -> None:
    spent = sum(planner.total(t) or 0 for t in doc["trips"])
    out.print(f"Presupuesto: {euros(budget)}. " + (
        f"Faltan {euros(spent - budget)}. Busca otra combinación con `trenes optimizar {doc['name']} "
        f"--presupuesto {budget / 100:g}`." if spent > budget else
        f"Quedan {euros(budget - spent)}." if all(map(planner.is_complete, doc["trips"])) else
        "No sé si el plan cabe: hay viajes sin precio."))
