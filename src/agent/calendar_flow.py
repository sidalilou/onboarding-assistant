"""Blocage dans l'agenda personnel : aucun outil modèle et aucun accès à l'agenda en arrière-plan."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol
from urllib.parse import urlencode
from weakref import WeakValueDictionary
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .identity import UserIdentity
from .labels import date_label
from .orchestrator import normalize
from .storage import ConversationStore

logger = logging.getLogger(__name__)

SUBJECT = "Remise du PC · créneau personnel"
PREVIEW = "preview_calendar_slot"
CONFIRM = "confirm_calendar_slot"


class CalendarUnavailableBeforeWrite(Exception):
    """Absence certaine de délégation AVANT tout envoi mutatif ; le brouillon manuel est sûr."""


class CalendarConsentRequired(CalendarUnavailableBeforeWrite):
    """Rien n'a été envoyé : l'utilisateur doit d'abord autoriser l'accès délégué à son agenda (une fois)."""

    def __init__(self, url: str):
        super().__init__('consent_required')
        self.url = url


class CalendarWriter(Protocol):
    """Callable délégué pour l'utilisateur du tour : sujet fixe, sans lieu ni invités.

    Retourne uniquement l'identifiant vérifié de l'événement, sinon lève une exception.
    Le transport reçoit une clé stable ; l'assistant ne réessaie jamais une écriture incertaine.
    """

    async def __call__(self, *, start: str, end: str, transaction_id: str) -> str: ...


_INTENT = re.compile(r"(?:bloque|bloquer|bloquez)\s+(?:le|ce|mon)\s+creneau\b")
_TIME = re.compile(r"(?:\s+a\s+(\d{1,2})\s*(?:h\s*(\d{2})?|:(\d{2})))?(?:\s+dans mon agenda)?")


def calendar_command(text: str) -> tuple[bool, str | None]:
    """None = demande imprécise ; chaîne vide = le seul créneau proposé, sans horaire imposé."""
    text = normalize(text).strip().rstrip(" .!?")
    intent = _INTENT.match(text)
    if not intent:
        return False, None
    match = _TIME.fullmatch(text[intent.end():])
    if not match:
        return True, None  # Ne pas ignorer une autre heure, une date ou une condition dans la phrase.
    if not match[1]:
        return True, ""
    h, m = int(match[1]), int(match[2] or match[3] or 0)
    return True, f"{h:02}:{m:02}" if h < 24 and m < 60 else None


@dataclass(frozen=True)
class CalendarSlot:
    ticket_id: str
    reference: str
    start: datetime
    end: datetime

    @classmethod
    def from_progress(cls, progress: dict[str, Any], slot: dict[str, Any] | None) -> CalendarSlot | None:
        if not slot or not progress.get("ticketId") or not progress.get("reference"):
            return None
        if slot.get("slotState") != "accepted":
            return None  # Agenda personnel : rendez-vous accepté seulement, jamais une simple proposition.
        try:
            start, end = (datetime.fromisoformat(slot[key]) for key in ("slotStart", "slotEnd"))
            if start.utcoffset() is None or end.utcoffset() is None:
                return None  # Ne jamais supposer un fuseau à partir d'un libellé d'affichage.
            start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
        except (TypeError, ValueError, OverflowError, KeyError):
            return None
        if start <= datetime.now(timezone.utc) or end <= start:
            return None
        return cls(progress["ticketId"], progress["reference"], start, end)

    def when(self, tz: str) -> str:
        try:
            zone = ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError):
            tz, zone = "UTC", timezone.utc
        start, end = self.start.astimezone(zone), self.end.astimezone(zone)
        fmt = "%H:%M:%S" if start.second or end.second else "%H:%M"
        if start.date() == end.date() and start.utcoffset() == end.utcoffset():
            return f"{date_label(start)} de {start:{fmt}} à {end:{fmt}} ({tz})"
        return f"{date_label(start)} à {start:{fmt} %z} → {date_label(end)} à {end:{fmt} %z} ({tz})"

    def transaction_id(self, identity: UserIdentity) -> str:
        key = ["onboarding:personal-calendar:v1", identity.tenant_id, identity.object_id, self.ticket_id,
               self.start.isoformat(), self.end.isoformat()]
        return str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(key)))

    def outlook_url(self) -> str:
        params = {"path": "/calendar/action/compose", "rru": "addevent", "subject": SUBJECT,
                  "startdt": self.start.isoformat(), "enddt": self.end.isoformat()}
        return "https://outlook.office.com/calendar/deeplink/compose?" + urlencode(params)


class CalendarCards:
    """Un bouton n'est valable que pour sa phase, son destinataire et sa proposition exacte.

    Le stockage partagé conserve la transaction, la phase et l'expiration UTC sous un
    nonce aléatoire propre à la carte. Le nonce ne contient aucune donnée de calendrier.
    """

    def __init__(self, store: ConversationStore, ttl: float, clock: Callable[[], float] = time.time) -> None:
        self.store, self.ttl, self.clock = store, ttl, clock
        self._locks: WeakValueDictionary[tuple[str, str], asyncio.Lock] = WeakValueDictionary()

    def lock(self, owner: tuple[str, str]) -> asyncio.Lock:
        return self._locks.setdefault(owner, asyncio.Lock())

    async def issue(self, action: str, tx: str) -> str | None:
        nonce = secrets.token_hex(20)
        try:
            await self.store.set(f"calendar-card:{nonce}", {"tx": tx, "phase": action, "expires": self.clock() + self.ttl})
        except Exception:
            logger.warning("calendar_card_storage_unavailable")
            return None  # Le dossier et la navigation restent disponibles sans le bouton agenda.
        return nonce

    async def valid(self, handle: Any, action: str, tx: str) -> bool:
        if not isinstance(handle, str) or not re.fullmatch(r"[0-9a-f]{40}", handle):
            return False
        key = f"calendar-card:{handle}"
        try:
            record = await self.store.get(key)
            if not record or record.get("tx") != tx or record.get("phase") != action:
                return False
            if self.clock() >= record["expires"]:
                await self.store.delete(key)
                return False
            return True
        except Exception:
            logger.warning("calendar_card_storage_unavailable")
            return False
