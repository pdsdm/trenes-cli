import functools
import json
import re
import unicodedata
from dataclasses import dataclass
from difflib import get_close_matches
from importlib import resources

from trenes.core.errors import UsageError

GROUP_STATIONS = {
    "ANTEQ": "02003", "BARCE": "71801", "ELCHE": "03410", "SEGOV": "08004", "TARRA": "04104",
    "VALEN": "03216", "ZARAG": "04040",
}
IRYO_CODES = {
    "60000", "17000", "03216", "03208", "04040", "50500", "51003", "60911", "71801", "60600", "02003",
    "04104", "54413", "37200", "37700",
}


@dataclass(frozen=True)
class Station:
    code: str
    name: str
    group: bool = False
    main: bool = False

    def code_for(self, operator: str) -> str | None:
        if operator == "renfe":
            return self.code
        if self.code == "MADRI":
            return "MT1" if operator == "ouigo" else "X0000"
        uic = GROUP_STATIONS.get(self.code, self.code)
        if operator == "ouigo":
            return f"71{uic}" if f"71{uic}" in ouigo_connections() else None
        return uic if uic in IRYO_CODES else None

    def to_dict(self) -> dict:
        return {"code": self.code, "name": self.name, "ouigo": self.code_for("ouigo"), "iryo": self.code_for("iryo")}


def _data(name: str) -> list[dict]:
    return json.loads(resources.files("trenes").joinpath("data", name).read_text(encoding="utf-8"))


@functools.cache
def all_stations() -> list[Station]:
    return [Station(**item) for item in _data("renfe_stations.json")]


@functools.cache
def names() -> dict[str, str]:
    return {s.code: s.name for s in all_stations()}


@functools.cache
def ouigo_connections() -> dict[str, set[str]]:
    return {s["code"]: set(s["connected"]) for s in _data("ouigo_stations.json")}


def ouigo_serves(origin: Station, destination: Station) -> bool:
    a, b = origin.code_for("ouigo"), destination.code_for("ouigo")
    return bool(a and b and (b in ouigo_connections()[a] or a in ouigo_connections()[b]))


def iryo_serves(origin: Station, destination: Station) -> bool:
    return bool(origin.code_for("iryo") and destination.code_for("iryo"))


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower().replace("(todas)", " ")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _rank(query: str, station: Station) -> int | None:
    if query.strip().upper() == station.code:
        return 0
    q, name = normalise(query), normalise(station.name)
    if not q:
        return None
    if name == q:
        return 1
    if name.startswith(q + " ") or name.startswith(q):
        return 2
    if f" {q}" in name:
        return 3
    return None


PREFERRED = {"cuenca": "03208"}
SHORT_NAMES = {
    "atocha": "Atocha", "chamartin": "Chamartín", "sants": "Sants", "joaquin sorolla": "J. Sorolla",
    "santa justa": "Santa Justa", "maria zambrano": "M. Zambrano", "julio anguita": "J. Anguita",
    "fernando zobel": "F. Zóbel", "estacio del nord": "Est. Nord", "delicias": "Delicias",
}


def short_name(name: str) -> str:
    plain = normalise(name)
    for key, value in SHORT_NAMES.items():
        if key in plain:
            return value
    name = name.replace(" - ", "-").replace(" (Todas)", "")
    return name if len(name) <= 20 else name[:19] + "…"


def title_name(name: str) -> str:
    return name.replace(" (Todas)", "")


def _ranked(query: str) -> list[tuple[int, Station]]:
    hits = [(r, s) for s in all_stations() if (r := _rank(query, s)) is not None]
    return sorted(hits, key=lambda h: (h[0], not h[1].group, not h[1].main, len(h[1].name), h[1].name))


def find(query: str, limit: int = 20) -> list[Station]:
    return [s for _, s in _ranked(query)[:limit]]


def resolve(query: str) -> Station:
    query = PREFERRED.get(normalise(query), query)
    hits = _ranked(query)
    if not hits:
        known = {normalise(s.name): s.name for s in all_stations()}
        close = get_close_matches(normalise(query), list(known), n=3, cutoff=0.6)
        hint = f" ¿Quieres decir {', '.join(known[c] for c in close)}?" if close else ""
        raise UsageError(f"Ninguna estación coincide con {query!r}.{hint}")
    rank, best = hits[0]
    tied = [s for r, s in hits if r == rank and s.group == best.group and s.main == best.main]
    if rank >= 2 and len(tied) > 1:
        options = "; ".join(f"{s.name} ({s.code})" for s in tied[:5])
        raise UsageError(f"{query!r} coincide con varias estaciones: {options}. Usa un código o un nombre más largo.")
    return best
