"""Libellés préformatés côté agent pour les cartes (contrat M365) et les réponses.

Règle produit : un créneau de remise est présenté comme proposé, jamais comme
réservé ou confirmé, tant que le nouvel arrivant ne l'a pas accepté (statut
`accepted` du dossier, posé par sa réponse ou par les RH pour lui).
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MONTHS = [
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
]

SLOT_STATUS_LABEL = "Créneau proposé — non réservé dans votre agenda"
SLOT_ACCEPTED_LABEL = "Rendez-vous confirmé — vous avez accepté ce créneau"
SLOT_ACCEPTED_BY_HR_LABEL = "Rendez-vous confirmé — accord transmis par les RH"
HANDOVER_PROPOSED = "proposed"
HANDOVER_ACCEPTED = "accepted"

TICKET_STATUS_LABELS = {
    "new": "Nouvelle",
    "open": "Ouverte",
    "in_progress": "En cours",
    "pending": "En attente",
    "waiting": "En attente",
    "on_hold": "En attente",
    "resolved": "Résolue",
    "closed": "Clôturée",
    "cancelled": "Annulée",
}

TASK_STATE_LABELS = {"done": "Terminée", "in_progress": "En cours", "todo": "À faire"}
_DONE = {"done", "completed", "complete", "closed", "resolved", "finished"}
_IN_PROGRESS = {"in_progress", "inprogress", "doing", "started", "ongoing", "pending"}


def task_state(status: Any) -> str:
    """Statut libre de l'API -> done | in_progress | todo (contrat des cartes)."""
    value = str(status or "").strip().lower().replace("-", "_").replace(" ", "_")
    if value in _DONE:
        return "done"
    if value in _IN_PROGRESS:
        return "in_progress"
    return "todo"


def ticket_status_label(status: Any) -> str:
    value = str(status or "").strip().lower()
    return TICKET_STATUS_LABELS.get(value, value.replace("_", " ").capitalize() or "Inconnu")


def _zone(name: str):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def date_label(value: date | datetime) -> str:
    day = "1er" if value.day == 1 else str(value.day)
    return f"{day} {MONTHS[value.month - 1]} {value.year}"


def parse_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def arrival_date_label(value: Any) -> str:
    if not value:
        return "Non renseignée"
    try:
        return date_label(date.fromisoformat(str(value)[:10]))
    except ValueError:
        return str(value)


def datetime_label(value: Any, tz: str) -> str:
    parsed = parse_datetime(value)
    if parsed is None:
        return ""
    local = parsed.astimezone(_zone(tz))
    return f"{date_label(local)} à {local:%H:%M}"


def slot_labels(onboarding: dict[str, Any] | None, tz: str) -> dict[str, str] | None:
    """Libellés du créneau, seulement s'il est proposé (`proposed`) ou accepté (`accepted`)."""
    status = (onboarding or {}).get("handoverStatus")
    if status not in (HANDOVER_PROPOSED, HANDOVER_ACCEPTED):
        return None
    start = parse_datetime(onboarding.get("handoverStartAt"))
    end = parse_datetime(onboarding.get("handoverEndAt"))
    if start is None or end is None:
        return None
    zone = _zone(tz)
    start, end = start.astimezone(zone), end.astimezone(zone)
    accepted = status == HANDOVER_ACCEPTED
    return {
        "slotStart": onboarding["handoverStartAt"],
        "slotEnd": onboarding["handoverEndAt"],
        "slotDateLabel": date_label(start),
        "slotStartLabel": f"{start:%H:%M}",
        "slotEndLabel": f"{end:%H:%M}",
        "slotState": status,
        "slotProposed": not accepted,
        "slotStatusLabel": (SLOT_ACCEPTED_BY_HR_LABEL if onboarding.get("handoverAnsweredBy") == "hr"
                            else SLOT_ACCEPTED_LABEL) if accepted else SLOT_STATUS_LABEL,
        "locationLabel": onboarding.get("location") or "Lieu à préciser par le support",
    }


def slot_sentence(slot: dict[str, str]) -> str:
    when = f"le {slot['slotDateLabel']} de {slot['slotStartLabel']} à {slot['slotEndLabel']} ({slot['locationLabel']})"
    if slot.get("slotState") == HANDOVER_ACCEPTED:
        return f"Remise du PC : {slot['slotStatusLabel'].lower()} — {when}."
    return (f"Remise du PC : {SLOT_STATUS_LABEL.lower()}, en attente de votre réponse — {when}. "
            "Répondez « Ce créneau me convient » ou « Proposer un autre créneau ».")
