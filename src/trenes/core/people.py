import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime

from trenes.core import discounts, family_cards, schedule
from trenes.core.errors import UsageError
from trenes.core.stations import normalise

DOCUMENTS = {"dni": "DNI", "nie": "NIE", "pasaporte": "Pasaporte"}
LETTERS = "TRWAGMYFPDXBNJZSQVHLCKE"
REGIONS = ("Andalucía", "Aragón", "Asturias", "Baleares", "Canarias", "Cantabria", "Castilla-La Mancha",
           "Castilla y León", "Cataluña", "Ceuta", "Comunidad Valenciana", "Extremadura", "Galicia", "La Rioja",
           "Madrid", "Melilla", "Murcia", "Navarra", "País Vasco")
CHILD_FROM = 4
ADULT_FROM = 14
EMAIL = re.compile(r"[^@\s]+@[^@\s.]+(\.[^@\s.]+)+")


def email(text: str) -> str:
    text = text.strip()
    if not EMAIL.fullmatch(text):
        raise UsageError("El email no es válido.")
    return text


def phone(text: str) -> str:
    plain = re.sub(r"[\s().-]", "", text)
    if plain.startswith("00"):
        plain = "+" + plain[2:]
    if re.fullmatch(r"[6-9][0-9]{8}", plain):
        plain = "+34" + plain
    if not re.fullmatch(r"\+[1-9][0-9]{6,14}", plain) or plain.startswith("+34") and len(plain) != 12:
        raise UsageError("El teléfono no es válido. Usa el prefijo, por ejemplo +34 600 000 000.")
    return plain


def birth(text: str) -> str:
    for pattern in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            day = datetime.strptime(text.strip(), pattern).date()
        except ValueError:
            continue
        if date(1900, 1, 1) <= day < schedule.today():
            return day.isoformat()
    raise UsageError("La fecha de nacimiento no es válida. Usa 31/12/1990 o 1990-12-31.")


def age_on(person: dict, day: date) -> int | None:
    if not person.get("birth"):
        return None
    born = date.fromisoformat(person["birth"])
    return day.year - born.year - ((day.month, day.day) < (born.month, born.day))


def group(person: dict, day: date) -> str:
    age = age_on(person, day)
    if age is None or age >= ADULT_FROM:
        return "adult"
    return "child" if age >= CHILD_FROM else "baby"


def document_type(text: str) -> str:
    kind = normalise(text)
    if kind not in DOCUMENTS:
        raise UsageError(f"El tipo de documento es {', '.join(DOCUMENTS)}.")
    return kind


def document(text: str, kind: str) -> str:
    plain = re.sub(r"[\s.-]", "", text).upper()
    if kind == "pasaporte":
        valid = bool(re.fullmatch(r"[A-Z0-9]{5,20}", plain))
    else:
        shape = re.fullmatch(r"[0-9]{8}[A-Z]" if kind == "dni" else r"[XYZ][0-9]{7}[A-Z]", plain)
        digits = plain[:-1].translate(str.maketrans("XYZ", "012"))
        valid = bool(shape) and LETTERS[int(digits) % 23] == plain[-1]
    if not valid:
        raise UsageError(f"El número de {DOCUMENTS[kind]} no es válido.")
    return plain


def region(text: str) -> str:
    found = next((r for r in REGIONS if normalise(r) == normalise(text)), None)
    if not found:
        raise UsageError(f"No conozco esa comunidad. Usa {', '.join(REGIONS)}.")
    return found


def card_number(text: str) -> str:
    plain = " ".join(text.split())
    if not plain or len(plain) > 40 or not plain.isprintable():
        raise UsageError("El número de carné no es válido.")
    return plain


def yes_no(text: str) -> str:
    plain = normalise(text)
    if plain in ("si", "s", "yes", "y"):
        return "si"
    if plain in ("no", "n"):
        return "no"
    raise UsageError("Responde si o no.")


QUESTIONS = (
    ("mobility", "¿Necesita movilidad reducida o silla de ruedas?"),
    ("companion", "¿Viaja con acompañante?"),
    ("atendo", "¿Pide asistencia en la estación (Renfe Atendo)?"),
    ("carne_joven", "¿Tiene carné joven?"),
)
ASSISTANCE = ("mobility", "companion", "atendo")
LABELS = {"mobility": "movilidad reducida", "companion": "acompañante", "atendo": "asistencia en estación",
          "carne_joven": "carné joven"}


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    parse: Callable[[str], str]


FIELDS = (
    Field("email", "Email", email),
    Field("phone", "Teléfono con prefijo", phone),
    Field("birth", "Fecha de nacimiento (31/12/1990)", birth),
    Field("document_type", f"Tipo de documento ({', '.join(DOCUMENTS)})", document_type),
    Field("document", "Número de documento", str),
    Field("region", "Comunidad autónoma del carné de familia numerosa", region),
    Field("card_number", "Número de carné", card_number),
)


ADULT_ONLY = {"email", "phone", "document_type", "document"}


def needed(person: dict) -> list[Field]:
    card = person.get("card")
    skip = set() if card in discounts.FAMILY else {"region"} if card else {"region", "card_number"}
    if group(person, schedule.today()) != "adult":
        skip |= ADULT_ONLY
    family = {"card_number": "Número del carné de familia numerosa"} if card in discounts.FAMILY else {}
    return [replace(f, label=family.get(f.key, f.label)) for f in FIELDS if f.key not in skip]


def missing(person: dict) -> list[Field]:
    return [f for f in needed(person) if not person.get(f.key)]


def fill(person: dict, values: dict[str, str]) -> dict:
    result = dict(person)
    allowed = {f.key for f in needed(person)} | ADULT_ONLY
    for field in FIELDS:
        if field.key not in values:
            continue
        if field.key not in allowed:
            raise UsageError(f"{field.label}: esta persona no tiene un descuento que lo necesite.")
        if field.key == "document":
            if not result.get("document_type"):
                raise UsageError("Falta el tipo de documento.")
            result["document"] = document(values["document"], result["document_type"])
            continue
        value = field.parse(values[field.key])
        if field.key == "document_type" and value != result.get("document_type"):
            result.pop("document", None)
        result[field.key] = value
    for key, _ in QUESTIONS:
        if key in values:
            result[key] = yes_no(values[key])
    region_name, number = result.get("region"), result.get("card_number")
    if region_name and number and not family_cards.accepts(region_name, number):
        raise UsageError(f"El número de carné no es válido. En {region_name} el formato es {family_cards.example(region_name)}.")
    return result


def assistance(person: dict) -> list[str]:
    return [LABELS[key] for key in ASSISTANCE if person.get(key) == "si"]


def renamed(old: dict, name: str, surname: str, card: str | None) -> dict:
    kept = {k: v for k, v in old.items() if card == old.get("card") or k not in ("region", "card_number")}
    return {**kept, "name": name, "surname": surname, "card": card}


def masked(number: str) -> str:
    return "•" * (len(number) - 3) + number[-3:]
