from dataclasses import asdict, dataclass, field
from datetime import date, datetime

OPERATORS = ("renfe", "ouigo", "iryo")


def known[T](value: T | None) -> T:
    if value is None:
        raise ValueError("Falta un dato necesario.")
    return value


@dataclass(frozen=True)
class Offer:
    name: str
    covers: tuple[str, ...]
    cents: int
    most: int = 1
    approx: bool = False
    code: str | None = None


@dataclass
class Fare:
    name: str
    total_cents: int
    family: str | None = None
    extras: list[Offer] | None = None

    def to_dict(self) -> dict:
        return {"name": self.name, "total_cents": self.total_cents, "family": self.family}


@dataclass
class Train:
    operator: str
    service: str
    kind: str
    departure: str
    arrival: str
    origin: str
    destination: str
    changes: int = 0
    available: bool = True
    fares: list[Fare] = field(default_factory=list)
    service_id: str | None = None
    fetched_at: str | None = None
    estimated: bool = False

    @property
    def key(self) -> str:
        return f"{self.operator}:{self.service}:{self.departure[:16]}"

    @property
    def leaves(self) -> datetime:
        return datetime.fromisoformat(self.departure)

    @property
    def arrives(self) -> datetime:
        return datetime.fromisoformat(self.arrival)

    @property
    def minutes(self) -> int:
        return int((self.arrives - self.leaves).total_seconds() // 60)

    @property
    def cheapest(self) -> Fare | None:
        return min(self.fares, key=lambda f: f.total_cents) if self.available and self.fares else None

    @property
    def cents(self) -> int:
        return known(self.cheapest).total_cents

    def to_dict(self) -> dict:
        return {**asdict(self), "fares": [f.to_dict() for f in self.fares], "key": self.key, "duration_minutes": self.minutes}

    @classmethod
    def from_dict(cls, raw: dict) -> "Train":
        data = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__}
        data["fares"] = [Fare(**f) for f in raw.get("fares", [])]
        return cls(**data)


@dataclass
class SearchResult:
    operator: str
    day: date
    status: str
    trains: list[Train] = field(default_factory=list)
    message: str | None = None
    fetched_at: str | None = None
    cached: bool = False

    def to_dict(self) -> dict:
        return {"operator": self.operator, "date": self.day.isoformat(), "status": self.status,
                "message": self.message, "fetched_at": self.fetched_at, "cached": self.cached,
                "trains": [t.to_dict() for t in self.trains]}

    @classmethod
    def from_dict(cls, raw: dict) -> "SearchResult":
        return cls(raw["operator"], date.fromisoformat(raw["date"]), raw["status"],
                   [Train.from_dict(t) for t in raw["trains"]], raw["message"], raw["fetched_at"], raw["cached"])


def useful(trains: list[Train]) -> list[Train]:
    def beaten(train: Train) -> bool:
        if not train.changes:
            return False
        if not train.cheapest:
            return True
        mine = (train.changes, -train.leaves.timestamp(), train.arrives.timestamp(), train.cheapest.total_cents)
        for other in trains:
            if other is train or not other.cheapest:
                continue
            theirs = (other.changes, -other.leaves.timestamp(), other.arrives.timestamp(), other.cheapest.total_cents)
            if theirs != mine and all(a <= b for a, b in zip(theirs, mine)):
                return True
        return False

    return [t for t in trains if not beaten(t)]


def adults_text(count: int) -> str:
    return "1 adulto" if count == 1 else f"{count} adultos"


def kids_text(children: int, babies: int) -> str:
    parts = []
    if children:
        parts.append("1 niño" if children == 1 else f"{children} niños")
    if babies:
        parts.append("1 bebé" if babies == 1 else f"{babies} bebés")
    return " y ".join(parts)


def travellers_text(adults: int, children: int = 0, babies: int = 0) -> str:
    return ", ".join(filter(None, (adults_text(adults), kids_text(children, babies))))


def euros(cents: int | None, estimated: bool = False) -> str:
    if cents is None:
        return "-"
    return ("≈" if estimated else "") + f"{cents / 100:.2f}".replace(".", ",") + "\u00a0€"
