from datetime import date, timedelta

from trenes.core import schedule
from trenes.core.errors import UsageError
from trenes.core.plans import Plan
from trenes.storage import store

COPIED = ("origin", "destination", "out", "back", "people", "max_price_cents", "prefer", "operators", "direct",
          "arrive_by", "flexible", "children", "babies", "kid_people")
SAME_WEEK = timedelta(days=3)


def load(name: str) -> tuple[str, dict]:
    saved = store.profiles()
    found = next((n for n in saved if n.casefold() == name.casefold()), None)
    if not found:
        raise UsageError(f"No hay ningún perfil {name!r}. Perfiles: {', '.join(saved) or 'ninguno'}.")
    return found, saved[found]


def from_plan(plan: Plan, budget_cents: int | None, target_cents: int | None) -> dict:
    target = target_cents if target_cents is not None else plan.get("watch", {}).get("target_cents")
    return {**{k: v for k, v in plan.items() if k in COPIED}, "cards": store.saved_cards(plan),
            "budget_cents": (plan.get("budget_cents") if budget_cents is None else budget_cents) or None, "target_cents": target or None}


def plans_of(name: str, profile: dict) -> list[Plan]:
    plans = map(store.load_plan, store.plan_names())
    return [p for p in plans if p.get("profile") == name
            and (p["origin"], p["destination"]) == (profile["origin"], profile["destination"])]


def next_month(plans: list[Plan]) -> str:
    today = schedule.today()
    last = max((date.fromisoformat(t["out"]) for p in plans for t in p["trips"]), default=None)
    if not last or (last.year, last.month) < (today.year, today.month):
        return f"{today:%Y-%m}"
    return f"{last.replace(day=1) + timedelta(days=31):%Y-%m}"


def planned(plans: list[Plan], day: date) -> str | None:
    return next((p["name"] for p in plans for t in p["trips"]
                 if abs(date.fromisoformat(t["out"]) - day) <= SAME_WEEK), None)
