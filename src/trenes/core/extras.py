from dataclasses import dataclass
from itertools import combinations

from trenes.core.errors import UsageError
from trenes.core.models import Fare, Offer, Train
from trenes.core.stations import normalise

LABELS = {
    "asiento": "elegir asiento", "asiento-xl": "asiento ancho (XL)", "maleta": "maleta grande",
    "cambios": "cambios gratis", "reembolso": "reembolso al cancelar", "mascota": "mascota en transportín",
    "bici": "bicicleta desmontada en funda", "comida": "comida", "silencio": "coche en silencio",
    "ouifun": "entretenimiento OUIFUN",
}
ALIASES = {"xl": "asiento-xl", "asiento ancho": "asiento-xl", "equipaje": "maleta", "maletas": "maleta",
           "cambio": "cambios", "flex": "cambios", "reembolsable": "reembolso", "cancelar": "reembolso",
           "mascotas": "mascota", "perro": "mascota", "gato": "mascota", "bicicleta": "bici", "bicis": "bici",
           "menu": "comida", "asientos": "asiento"}
COUNTED = ("maleta", "mascota", "bici")
SMALL_STEP_CENTS = 500
NOTHING = ("", "no", "nada", "ninguno", "none")

Wants = dict[str, int]


def parse(text: str | None) -> Wants:
    wants: Wants = {}
    if normalise(text or "") in NOTHING:
        return wants
    for part in (text or "").split(","):
        name, _, number = part.partition(":")
        plain = normalise(name)
        code = ALIASES.get(plain, plain.replace(" ", "-"))
        if code not in LABELS:
            raise UsageError(f"No conozco el extra {name.strip()!r}. Usa {', '.join(LABELS)}.")
        count = number.strip() or "1"
        if not count.isascii() or not count.isdigit() or not 1 <= int(count) <= 18 or number and code not in COUNTED:
            raise UsageError(f"{part.strip()!r} no es válido. Solo {', '.join(COUNTED)} llevan número, como maleta:2.")
        wants[code] = int(count)
    return wants


@dataclass(frozen=True)
class Pick:
    offer: Offer
    units: int

    @property
    def cents(self) -> int:
        return self.offer.cents * self.units


@dataclass(frozen=True)
class Quote:
    fare: Fare
    total_cents: int
    picks: tuple[Pick, ...]
    missing: tuple[str, ...]

    @property
    def approx(self) -> bool:
        return any(p.offer.approx for p in self.picks)

    @property
    def paid(self) -> list[Pick]:
        return [p for p in self.picks if p.cents]


def _units(offer: Offer, wants: Wants, adults: int) -> int:
    code = offer.covers[0]
    return wants.get(code, adults) if code in COUNTED else adults


def _fits(offer: Offer, wants: Wants, adults: int) -> bool:
    return offer.covers[0] not in COUNTED or _units(offer, wants, adults) <= offer.most * adults


def quote(fare: Fare, wants: Wants, adults: int) -> Quote:
    useful = [o for o in fare.extras or [] if set(o.covers) & set(wants) and _fits(o, wants, adults)]
    possible = {code for o in useful for code in o.covers}
    needed = set(wants) & possible
    best: tuple[Pick, ...] = ()
    cost: tuple[int, int] | None = None
    for size in range(len(useful) + 1):
        for group in combinations(useful, size):
            if needed <= {code for o in group for code in o.covers}:
                picks = tuple(Pick(o, _units(o, wants, adults)) for o in group)
                now = sum(p.cents for p in picks), size
                if cost is None or now < cost:
                    best, cost = picks, now
    return Quote(fare, fare.total_cents + sum(p.cents for p in best), best,
                 tuple(code for code in wants if code not in possible))


def known(train: Train) -> bool:
    return any(f.extras is not None for f in train.fares)


def quotes(train: Train, wants: Wants, adults: int) -> list[Quote]:
    fares = [f for f in train.fares if f.extras is not None or not wants] or train.fares
    return sorted((quote(f, wants, adults) for f in fares),
                  key=lambda q: (len(q.missing), q.total_cents, -q.fare.total_cents))


def included(fare: Fare) -> list[str]:
    free = {code for o in fare.extras or [] if not o.cents for code in o.covers}
    return [code for code in LABELS if code in free]


@dataclass(frozen=True, eq=False)
class Upgrade:
    quote: Quote
    more_cents: int
    loose_cents: int
    perks: tuple[str, ...]
    unsold: tuple[str, ...]

    @property
    def saves(self) -> int:
        return self.loose_cents - self.more_cents


def upgrades(options: list[Quote], wants: Wants, adults: int) -> list[Upgrade]:
    if not options:
        return []
    best, found = options[0], []
    have = set(included(best.fare)) | set(wants)
    for other in options[1:]:
        perks = tuple(code for code in included(other.fare) if code not in have)
        if len(other.missing) > len(best.missing) or not perks:
            continue
        full = quote(best.fare, {**wants, **{code: adults if code in COUNTED else 1 for code in perks}}, adults)
        found.append(Upgrade(other, other.total_cents - best.total_cents, full.total_cents - best.total_cents, perks,
                             tuple(code for code in perks if code in full.missing)))
    value = max((u for u in found if u.saves > 0), key=lambda u: u.saves, default=None)
    small = min((u for u in found if u.unsold and u.more_cents <= SMALL_STEP_CENTS * adults),
                key=lambda u: u.more_cents, default=None)
    return list(dict.fromkeys(filter(None, (small, value))))
