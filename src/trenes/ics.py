from datetime import datetime, timezone

from trenes.core.errors import UsageError
from trenes.core.models import Train
from trenes.core.plans import Booking, Direction, Plan, Trip
from trenes.core.schedule import MADRID
from trenes.planning import planner

STATE_WORDS = {"planned": "pendiente", "opened": "abierto", "paid": "pagado", "failed": "no pagado",
               "unknown": "dudoso"}


def escape(text: str) -> str:
    text = text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return text.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")


def fold(line: str) -> str:
    parts, size = [""], 0
    for char in line:
        width = len(char.encode())
        if size + width > 75:
            parts.append("")
            size = 1
        parts[-1] += char
        size += width
    return "\r\n ".join(parts)


def utc(moment: datetime) -> str:
    moment = moment if moment.tzinfo else moment.replace(tzinfo=MADRID)
    return f"{moment.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}"


def event(plan: Plan, trip: Trip, booking: Booking, direction: Direction, train: Train, stamp: str) -> list[str]:
    operator = booking["operator"].capitalize()
    paid = booking["state"] == "paid"
    title = f"{operator} {train.origin} → {train.destination}"
    details = [f"Tren: {operator}" + ("" if train.operator == "iryo" else f" {train.service}"),
               f"Trayecto: {planner.DIRECTION_WORDS[direction]}, viaje {trip['n']} del plan {plan['name']}"]
    if booking.get("locator"):
        details.append(f"Localizador: {booking['locator']}")
    if not paid:
        details.append(f"Estado: {STATE_WORDS.get(booking['state'], booking['state'])}")
    uid = f"{plan['name']}-{plan['origin']}-{plan['destination']}-{trip['out']}-{direction}@trenes"
    return ["BEGIN:VEVENT", f"UID:{escape(uid)}", f"DTSTAMP:{stamp}", f"DTSTART:{utc(train.leaves)}",
            f"DTEND:{utc(train.arrives)}", f"SUMMARY:{escape(title if paid else f'No comprado: {title}')}",
            f"LOCATION:{escape(train.origin)}", f"DESCRIPTION:{escape(chr(10).join(details))}",
            f"STATUS:{'CONFIRMED' if paid else 'TENTATIVE'}", "END:VEVENT"]


def calendar(plan: Plan, only_paid: bool = True) -> str:
    stamp = utc(datetime.now(timezone.utc))
    events = []
    for trip in plan["trips"]:
        for booking in trip["bookings"]:
            if booking["state"] != "paid" and (only_paid or trip["skip"]):
                continue
            for direction, key in booking["trains"].items():
                if train := planner.train_of(trip, direction, key):
                    events += event(plan, trip, booking, direction, train, stamp)
    if not events:
        raise UsageError(f"El plan {plan['name']!r} no tiene trenes {'pagados' if only_paid else 'elegidos'}.")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//trenes//trenes//ES", "CALSCALE:GREGORIAN", *events,
             "END:VCALENDAR"]
    return "".join(f"{fold(line)}\r\n" for line in lines)
