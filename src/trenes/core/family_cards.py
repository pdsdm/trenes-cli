import re

FORMATS: dict[str, tuple[str, str] | None] = {
    "Andalucía": None,
    "Aragón": None,
    "Asturias": None,
    "Baleares": None,
    "Canarias": None,
    "Cantabria": None,
    "Castilla-La Mancha": None,
    "Castilla y León": None,
    "Cataluña": None,
    "Ceuta": None,
    "Comunidad Valenciana": None,
    "Extremadura": None,
    "Galicia": None,
    "La Rioja": None,
    "Madrid": None,
    "Melilla": None,
    "Murcia": None,
    "Navarra": None,
    "País Vasco": None,
}


def example(region: str) -> str | None:
    found = FORMATS.get(region)
    return found[1] if found else None


def accepts(region: str, number: str) -> bool:
    found = FORMATS.get(region)
    return found is None or re.fullmatch(found[0], number) is not None
