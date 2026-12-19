"""Plain text shared by the command line and interactive views."""

from trenes.core.models import Train

STATE_WORDS = {"planned": "pendiente", "opened": "abierto", "paid": "pagado", "failed": "no pagado", "unknown": "dudoso"}


def train_kind(train: Train) -> str:
    kinds = dict.fromkeys(k.strip().upper().removeprefix("AVE ") for k in train.kind.split("+"))
    return "+".join(kinds)


def service_suffix(train: Train) -> str:
    return "" if train.operator == "iryo" else f" {train.service}"


def duration(train: Train) -> str:
    return f"{train.minutes // 60}h{train.minutes % 60:02d}"


def changes_text(train: Train) -> str:
    return f"{train.changes} transb." if train.changes else "directo"


def train_times(train: Train) -> str:
    return f"{train.leaves:%H:%M}-{train.arrives:%H:%M}"
