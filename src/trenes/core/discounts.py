from dataclasses import dataclass

from trenes.core.errors import UsageError
from trenes.core.models import Train
from trenes.core.plans import Plan
from trenes.core.stations import Station, normalise


@dataclass(frozen=True)
class Card:
    code: str
    label: str
    ouigo: str | None = None


CARDS = {c.code: c for c in (
    Card("familia-general", "Familia Numerosa General", "FAM3"),
    Card("familia-especial", "Familia Numerosa Especial", "FAM4"),
    Card("dorada", "Tarjeta Dorada"),
    Card("estudiante", "Carné ISIC", "ISIC"),
)}
ALIASES = {
    "familia numerosa general": "familia-general", "general": "familia-general",
    "familia numerosa especial": "familia-especial", "especial": "familia-especial",
    "tarjeta dorada": "dorada", "isic": "estudiante",
}
FAMILY = {"familia-general": 20, "familia-especial": 50}
FLAT_INTERCITY_CENTS = 500
NONE = ("ninguno", "ninguna", "no", "none")


def cards_of(plan: Plan) -> list[str | None]:
    return plan.get("cards") or [None] * plan["adults"]


def parse(text: str) -> str | None:
    plain = normalise(text)
    if plain in NONE:
        return None
    code = ALIASES.get(plain, plain.replace(" ", "-"))
    if code not in CARDS:
        raise UsageError(f"No conozco el descuento {text!r}. Usa {', '.join(CARDS)} o ninguno.")
    return code


def parse_list(text: str | None, adults: int | None) -> tuple[int, list[str | None]]:
    if text is None:
        return adults or 1, [None] * (adults or 1)
    cards = [parse(part) for part in text.split(",")]
    count = adults or len(cards)
    if len(cards) == 1:
        return count, cards * count
    if len(cards) != count:
        raise UsageError(f"Hay {count} adultos y {len(cards)} descuentos. Pon uno por persona, o uno solo para todos.")
    return count, cards


def _dorada(train: Train, each_cents: float | None) -> int:
    if each_cents == FLAT_INTERCITY_CENTS and train.kind.upper().strip() == "INTERCITY":
        return 0
    weekend = train.leaves.weekday() >= 5
    rates = []
    for kind in train.kind.upper().split("+"):
        if "AVLO" in kind:
            rates.append(0)
        elif "AVANT" in kind:
            rates.append(40 if weekend else 25)
        elif "REG" in kind or kind.strip() in ("MD", "MEDIA DISTANCIA"):
            rates.append(40)
        else:
            rates.append(25)
    return min(rates)


def percent(card: str | None, train: Train, abroad: bool = False, each_cents: float | None = None) -> int:
    if card in FAMILY:
        return 0 if abroad else FAMILY[card]
    if card == "dorada" and train.operator == "renfe":
        return _dorada(train, each_cents)
    return 0


def estimate(train: Train, cards: list[str | None], abroad: bool = False, children: int = 0) -> None:
    changed = False
    for fare in train.fares:
        each = fare.total_cents / (len(cards) + children)
        rates = [percent(card, train, abroad, each) for card in cards]
        if any(rates):
            fare.total_cents = sum(round(each * (100 - rate) / 100) for rate in rates) + round(each * children)
            changed = True
    train.estimated = train.estimated or changed


def is_abroad(*stations: Station) -> bool:
    return any(s.code.startswith("87") for s in stations)


def summary(cards: list[str | None]) -> str:
    counts = {c: cards.count(c) for c in CARDS if c in cards}
    if len(counts) == 1 and cards.count(None) == 0:
        return f"con {CARDS[next(iter(counts))].label}"
    return ", ".join(f"{n} con {CARDS[c].label}" for c, n in counts.items())
