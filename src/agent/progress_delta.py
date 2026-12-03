"""Comparaison de deux lectures collaborateur, sans appel à l'API de ticketing."""

from __future__ import annotations

import hashlib
import json
from typing import Any, TypedDict

from .labels import TASK_STATE_LABELS, slot_sentence


class ProgressSnapshot(TypedDict):
    reference: str
    done: int
    total: int
    tasks: dict[str, str]
    nextStep: str
    slot: dict[str, str] | None


def progress_snapshot(result: dict[str, Any]) -> ProgressSnapshot:
    """Ne conserver que les éléments publics utiles, pas les dates de mise à jour."""
    progress, slot = result["progress"], result.get("handoverSlot")
    return {
        "reference": progress["reference"],
        "done": progress["done"],
        "total": progress["total"],
        "tasks": {task["label"]: task["state"] for task in progress["tasks"]},
        "nextStep": progress["nextStepLabel"],
        "slot": {key: slot[key] for key in ("slotDateLabel", "slotStartLabel", "slotEndLabel", "locationLabel",
                                            "slotState", "slotStatusLabel") if key in slot}
        if slot else None,
    }


def legacy_hash(result: dict[str, Any]) -> str:
    """Ancien format : permet uniquement de migrer sans renvoyer le même point."""
    progress = result["progress"]
    fields = {"done": progress["done"], "total": progress["total"], "slot": result.get("handoverSlot")}
    return hashlib.sha256(json.dumps(fields, sort_keys=True, default=str).encode()).hexdigest()


def notification_text(current: ProgressSnapshot, previous: ProgressSnapshot | None) -> str:
    if previous and previous["reference"] != current["reference"]:
        previous = None  # Deux dossiers distincts ne constituent pas une transition.

    count = f"{current['done']}/{current['total']}"
    changes = []
    if previous:
        before = f"{previous['done']}/{previous['total']}"
        if before != count:
            count = f"{before} → {count}"
        for label, state in current["tasks"].items():
            if previous["tasks"].get(label) != state:
                changes.append(f"Étape « {label} » : {TASK_STATE_LABELS[state].lower()}.")
        for label in previous["tasks"]:
            if label not in current["tasks"]:
                changes.append(f"Étape « {label} » retirée du dossier.")

    parts = [f"Point sur votre dossier {current['reference']} (API de ticketing) : {count} étapes terminées.", *changes]
    if current["slot"]:
        parts.append(slot_sentence(current["slot"]))
    elif previous and previous["slot"]:
        parts.append("Aucun créneau de remise proposé pour le moment.")
    parts.append(f"Prochaine étape : {current['nextStep']}.")
    return " ".join(parts)
